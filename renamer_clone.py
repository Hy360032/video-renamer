"""Renamer - 完整 Fluent 版（仿 FilmNamer UI）"""
from concurrent.futures import Future
from threading import Event, Thread
from queue import Empty, SimpleQueue

import faulthandler
import json
import os
import re
import shutil
import sys
import time
import traceback
from pathlib import Path
from html import escape
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QSize, QEvent, QObject, QRectF, QTimer, QUrl, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPalette, QPen, QPixmap, QTextOption
from PySide6.QtWidgets import (
    QWidget, QAbstractButton, QVBoxLayout, QHBoxLayout, QFormLayout, QFileDialog,
    QHeaderView, QAbstractItemView, QTableWidgetItem, QProgressBar,
    QApplication, QMenu, QInputDialog as QtInputDialog, QDialog, QListWidget,
    QListWidgetItem, QDialogButtonBox, QMessageBox as QtMessageBox, QLabel, QSizePolicy, QStackedLayout, QStyle, QStyledItemDelegate, QTextBrowser,
)
from qfluentwidgets import (
    FluentWindow, FluentIcon, NavigationItemPosition, setTheme, setThemeColor, Theme,
    InfoBar, InfoBarPosition, IconWidget, CardWidget, StrongBodyLabel, BodyLabel, MessageBoxBase,
    CaptionLabel, LineEdit, PasswordLineEdit, ComboBox, SwitchButton,
    PushButton, PrimaryPushButton, TableWidget, ScrollArea, HyperlinkLabel, PlainTextEdit, setCustomStyleSheet, isDarkTheme, qconfig,
)

from qfluentwidgets.components.widgets.table_view import TableItemDelegate

import renamer


APP_NAME = "片鉴"
SAMPLE = {
    "{Title_CN}": "盗梦空间",
    "{Title_EN}": "Inception",
    "{Year}": "2010",
    "{tmdbid}": 272,
    "{Resolution}": "2160p",
    "{Source}": "WEB-DL",
    "{Video_Codec}": "HEVC",
    "{HDR}": "HDR10",
    "{Audio_Codec}": "DTS-HD.MA.5.1",
    "{Audio}": "DTS-HD MA 5.1",
    "{Channels}": "5.1",
    "{Group}": "Wiki",
    "{ext}": ".mkv",
    "{fps}": "23.976fps",
    "{bit_depth}": "10-bit",
}

NETWORK_SOURCE_MAP = {
    "netflix": "NF", "disney": "DSNP", "amazon": "AMZN", "prime video": "AMZN",
    "apple tv": "ATVP", "hbo": "HMAX", "hulu": "Hulu", "peacock": "PCOK",
    "paramount": "PMTP", "bbc": "iP", "itv": "ITV", "channel 4": "ALL4",
    "crunchyroll": "CR", "bilibili": "B-Global", "showtime": "SHO",
    "starz": "STARZ", "stan": "STAN", "canal": "CNAL", "sky": "SKY",
}


def infer_source(networks):
    if not networks:
        return ""
    text = " ".join(str(n) for n in networks).lower()
    for key, tag in NETWORK_SOURCE_MAP.items():
        if key in text:
            return tag
    return ""


class Config:
    PATH = Path.home() / "Documents" / "Renamer" / "config.json"
    DEFAULTS = {
        "tmdb_api_key": "",
        "tmdb_language": "zh-CN",
        "proxy_enabled": False,
        "proxy_host": "127.0.0.1:7890",
        "template": renamer.FILE_TPL,
        "folder_template": renamer.DEFAULT_FOLDER_TEMPLATE,
        "season_template": "Season {season}",
        "rules_path": "",
        "options_path": "",
        "recognition_files_optional": True,
        "default_folder": "",
        "theme": "Auto",
        "suffix": "",
        "analyze_engine": "ffprobe",
        "mediainfo_path": "",
        "ffprobe_path": "",
        "enable_tmdb_cache": False,
        "tmdb_cache_hours": 72,
        "folder_language": "CN",
        "log_path": str(Path.home() / "Documents" / "Renamer" / "rename_log.json"),
        "app_log_path": str(Path.home() / "Documents" / "Renamer" / "app.log"),
    }

    def __init__(self):
        self.data = dict(self.DEFAULTS)
        self.load()

    def load(self):
        try:
            if self.PATH.exists():
                saved = json.loads(self.PATH.read_text(encoding="utf-8"))
                if not saved.get("recognition_files_optional"):
                    for key, previous_default in (("rules_path", "custom_words.txt"), ("options_path", "options.yaml")):
                        if saved.get(key) == previous_default:
                            saved.pop(key)
                    saved["recognition_files_optional"] = True
                self.data.update(saved)
        except Exception:
            pass

    def save(self):
        try:
            self.PATH.parent.mkdir(parents=True, exist_ok=True)
            Path(self.PATH).write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            return False
        return True

    def get(self, key):
        return self.data.get(key, self.DEFAULTS.get(key))

    def set(self, key, value):
        self.data[key] = value
        self.save()


class OwnerModal(MessageBoxBase):
    def __init__(self, parent):
        self._owner_drag = None
        super().__init__(parent)
        self.setDraggable(False)
        self._owner = parent
        parent.installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is getattr(self, "_owner", None) and event.type() == QEvent.Resize:
            self.resize(event.size())
        if obj is self.windowMask:
            kind = event.type()
            owner = self.parentWidget()
            if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                bar = getattr(owner, "titleBar", None)
                if bar and bar.isVisible() and not owner.isMaximized() and not owner.isFullScreen():
                    cursor = event.globalPosition().toPoint()
                    pos = bar.mapFromGlobal(cursor)
                    if bar.rect().contains(pos) and bar.canDrag(pos) and not isinstance(bar.childAt(pos), QAbstractButton):
                        self._owner_drag = (cursor, owner.pos())
                        return True
            elif kind == QEvent.MouseMove and self._owner_drag is not None:
                if owner and event.buttons() & Qt.LeftButton:
                    cursor, origin = self._owner_drag
                    owner.move(origin + event.globalPosition().toPoint() - cursor)
                    return True
                self._owner_drag = None
            elif kind == QEvent.MouseButtonRelease:
                self._owner_drag = None
        return super().eventFilter(obj, event)


def exec_owned_dialog(dialog, parent):
    """Embed a Qt dialog so its controls remain modal without a second movable window."""
    owner = parent.window()
    if isinstance(owner, OwnerModal):
        owner = owner.parentWidget()
    if not getattr(owner, "titleBar", None):
        return dialog.exec()
    overlay = OwnerModal(owner)
    overlay.buttonGroup.hide()
    overlay.viewLayout.setContentsMargins(14, 12, 14, 12)
    if dialog.windowTitle():
        overlay.viewLayout.addWidget(styled_label(overlay.widget, dialog.windowTitle(), size=17, weight=700))
    hint = dialog.sizeHint()
    overlay.widget.setFixedWidth(min(owner.width() - 32, max(dialog.minimumWidth() + 28, hint.width() + 28, 370)))
    dialog.setParent(overlay.widget, Qt.Widget)
    overlay.viewLayout.addWidget(dialog)
    dialog.finished.connect(overlay.done)
    dialog.show()
    try:
        return overlay.exec()
    finally:
        dialog.finished.disconnect(overlay.done)
        dialog.hide()
        dialog.setParent(None)
        overlay.deleteLater()





class QInputDialog(QtInputDialog):
    @classmethod
    def getInt(cls, parent, title, label, value, low, high):
        dialog = cls(parent)
        dialog.setWindowTitle(title)
        dialog.setLabelText(label)
        dialog.setInputMode(cls.IntInput)
        dialog.setIntRange(low, high)
        dialog.setIntValue(value)
        accepted = bool(exec_owned_dialog(dialog, parent))
        return (dialog.intValue() if accepted else value), accepted


class QMessageBox(QtMessageBox):
    @classmethod
    def _show(cls, parent, icon, title, text, buttons, default):
        dialog = cls(icon, title, text, buttons, parent)
        dialog.setDefaultButton(default)
        exec_owned_dialog(dialog, parent)
        clicked = dialog.clickedButton()
        return dialog.standardButton(clicked) if clicked is not None else cls.NoButton

    @classmethod
    def question(cls, parent, title, text, buttons, default):
        return cls._show(parent, cls.Question, title, text, buttons, default)

    @classmethod
    def warning(cls, parent, title, text):
        return cls._show(parent, cls.Warning, title, text, cls.Ok, cls.Ok)


class TMDBSelectionDialog(QDialog):
    def __init__(self, candidates, parent=None):
        super().__init__(parent)
        self.setWindowTitle("TMDB选择对话框")
        self.candidates = candidates
        layout = QVBoxLayout(self)
        self.list = QListWidget(self)
        for c in candidates:
            label = f"{c.get('title_cn') or c.get('title') or ''} ({c.get('year','')}) [{c.get('media_type','')}]"
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, c)
            self.list.addItem(it)
        self.list.itemDoubleClicked.connect(lambda _: self.accept())
        layout.addWidget(self.list)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def get_selected(self):
        it = self.list.currentItem()
        if it:
            return it.data(Qt.UserRole)
        return self.candidates[0] if self.candidates else None


class TMDBManualSearchDialog(OwnerModal):
    def __init__(self, token, initial_query="", initial_year="", language="zh-CN", parent=None):
        super().__init__(parent.window())
        self.token = token
        self.language = language
        self.report_error = None
        self._lookup = None
        self._lookup_timer = QTimer(self)
        self._lookup_timer.setInterval(50)
        self._lookup_timer.timeout.connect(self._poll_lookup)
        self.finished.connect(self._discard_lookup)
        self.setWindowTitle("搜索TMDB")
        self.widget.setFixedWidth(min(550, parent.window().width() - 32))
        layout = self.viewLayout
        layout.setSpacing(10)
        layout.addWidget(styled_label(self.widget, "选择影视条目", size=20, weight=700))
        layout.addWidget(styled_label(self.widget, "请从搜索结果中选择正确的电影或剧集", size=12,
                                      light="#526779", dark="#a7b9ca"))

        filter_panel = QWidget(self.widget)
        filters = QHBoxLayout(filter_panel)
        filters.setContentsMargins(0, 0, 0, 0)
        filters.setSpacing(8)
        self.query_edit = LineEdit(filter_panel)
        self.query_edit.setPlaceholderText("输入影视名称")
        self.query_edit.setClearButtonEnabled(True)
        self.query_edit.setText(initial_query)
        self.query_edit.returnPressed.connect(self._on_search)
        self.year_edit = LineEdit(filter_panel)
        self.year_edit.setPlaceholderText("年份")
        self.year_edit.setFixedWidth(70)
        self.year_edit.setText(initial_year)
        self.year_edit.returnPressed.connect(self._on_search)
        self.type_combo = ComboBox(filter_panel)
        self.type_combo.addItems(["全部", "电视剧", "电影"])
        self.search_btn = PushButton(FluentIcon.SEARCH, "搜索", filter_panel)
        self.search_btn.clicked.connect(self._on_search)
        filters.addWidget(self.query_edit, 1)
        filters.addWidget(self.year_edit)
        filters.addWidget(self.type_combo)
        filters.addWidget(self.search_btn)
        layout.addWidget(filter_panel)

        self.result_list = QListWidget(self.widget)
        self.result_list.setSpacing(3)
        self.result_list.setAccessibleName("TMDB 匹配结果")
        themed_style(self.result_list,
                     "QListWidget { background: transparent; border: 0; outline: 0; }"
                     " QListWidget::item { border-bottom: 1px solid #e5edf3; border-radius: 6px; }"
                     " QListWidget::item:hover { background: #edf4f8; }"
                     " QListWidget::item:selected { background: #ddf3ef; }",
                     "QListWidget { background: transparent; border: 0; outline: 0; }"
                     " QListWidget::item { border-bottom: 1px solid #2d3d4d; border-radius: 6px; }"
                     " QListWidget::item:hover { background: #233444; }"
                     " QListWidget::item:selected { background: #24464a; }")
        self.result_list.itemDoubleClicked.connect(lambda _: self.accept())
        self.result_stack = QStackedLayout()
        self.result_stack.addWidget(self.result_list)
        self.result_status = styled_label(self.widget, "输入片名或 TMDB ID 开始搜索", size=13,
                                          light="#526779", dark="#a7b9ca")
        self.result_status.setTextFormat(Qt.PlainText)
        self.result_status.setWordWrap(True)
        self.result_status.setAlignment(Qt.AlignCenter)
        self.result_stack.addWidget(self.result_status)
        self.result_stack.setCurrentWidget(self.result_status)
        result_panel = QWidget(self.widget)
        result_panel.setLayout(self.result_stack)
        result_panel.setFixedHeight(245)
        layout.addWidget(result_panel)


        id_panel = QWidget(self.widget)
        panel_style(id_panel, "tmdbIdPanel",
                    "background: #f7fafc; border: 1px solid #e5edf3; border-radius: 8px;",
                    "background: #222f3d; border: 1px solid #344455; border-radius: 8px;")
        id_layout = QVBoxLayout(id_panel)
        id_layout.setContentsMargins(12, 10, 12, 12)
        id_layout.setSpacing(7)
        id_layout.addWidget(styled_label(id_panel, "手动输入TMDB ID", size=13, weight=600))
        id_row = QHBoxLayout()
        id_row.setSpacing(8)
        self.id_edit = LineEdit(id_panel)
        self.id_edit.setPlaceholderText("输入数字 ID")
        self.id_edit.returnPressed.connect(self._on_search_by_id)
        self.id_type_combo = ComboBox(id_panel)
        self.id_type_combo.addItems(["电视剧", "电影"])
        self.id_btn = PushButton("搜索", id_panel)
        self.id_btn.clicked.connect(self._on_search_by_id)
        id_row.addWidget(self.id_edit, 1)
        id_row.addWidget(self.id_type_combo)
        id_row.addWidget(self.id_btn)
        id_layout.addLayout(id_row)
        layout.addWidget(id_panel)

        self._ok_btn = self.yesButton
        self._ok_btn.setText("确认选择")
        self._ok_btn.setEnabled(False)
        self.cancelButton.setText("取消")
        self.result_list.currentItemChanged.connect(lambda *_: self._sync_accept())

    def _selected_type(self):
        return {"电视剧": "tv", "电影": "movie"}.get(self.type_combo.currentText())

    def _populate(self, cands):
        self.result_list.clear()
        for candidate in cands:
            title = str(candidate.get("title_cn") or candidate.get("title") or "未命名")
            original = str(candidate.get("original_title") or "")
            media = {"movie": "电影", "tv": "电视剧"}.get(candidate.get("media_type"), "未知类型")
            meta = f"{media}  ·  {candidate.get('year') or '年份未知'}  ·  TMDB {candidate.get('tmdbid') or '—'}"
            item = QListWidgetItem()
            item.setData(Qt.AccessibleTextRole, f"{title}，{meta}")
            item.setData(Qt.UserRole, candidate)
            item.setToolTip(f"{title}\n{original}\n{meta}" if original and original != title else f"{title}\n{meta}")
            item.setSizeHint(QSize(0, 61))
            self.result_list.addItem(item)
            row = QWidget(self.result_list)
            row.setAttribute(Qt.WA_TransparentForMouseEvents)
            box = QVBoxLayout(row)
            box.setContentsMargins(12, 5, 12, 5)
            box.setSpacing(2)
            name = styled_label(row, title, size=14, weight=700)
            name.setTextFormat(Qt.PlainText)
            name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            box.addWidget(name)
            detail = styled_label(row, f"{meta}   |   {original}" if original and original != title else meta,
                                  size=12, light="#526779", dark="#a7b9ca")
            detail.setTextFormat(Qt.PlainText)
            detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            box.addWidget(detail)
            self.result_list.setItemWidget(item, row)
        self.result_status.setText("没有找到匹配条目，试试其他片名、年份或按 ID 查询。")
        self.result_stack.setCurrentWidget(self.result_list if cands else self.result_status)
        self._sync_accept()

    def _sync_accept(self):
        self._ok_btn.setEnabled(self._lookup is None and self.result_list.currentItem() is not None)

    def _set_lookup_busy(self, busy):
        for button in (self.search_btn, self.id_btn):
            button.setEnabled(not busy)
        self._sync_accept()

    def _start_lookup(self, work, apply, error_title):
        if self._lookup is not None:
            return
        future = Future()
        self._lookup = (future, apply, error_title)
        self.result_list.clear()
        self.result_status.setText("正在查询 TMDB…")
        self.result_stack.setCurrentWidget(self.result_status)
        self._set_lookup_busy(True)

        def run():
            try:
                future.set_result(work())
            except Exception as exc:
                future.set_exception(exc)

        Thread(target=run, daemon=True, name="tmdb-picker").start()
        self._lookup_timer.start()

    def _poll_lookup(self):
        if self._lookup is None:
            return
        future, apply, error_title = self._lookup
        if not future.done():
            return
        self._discard_lookup()
        try:
            result = future.result()
        except Exception as exc:
            if self.report_error is not None:
                self.report_error(exc)
            self.result_status.setText(f"{error_title}：{renamer.redact_log(exc)}")
            return
        apply(result)

    def _discard_lookup(self, *_):
        self._lookup_timer.stop()
        self._lookup = None
        self._set_lookup_busy(False)

    def accept(self):
        if self._lookup is None and self.get_selected() is not None:
            super().accept()

    def _on_search(self):
        query = self.query_edit.text().strip()
        if not query:
            return
        year = self.year_edit.text().strip()
        token, language, media_type = self.token, self.language, self._selected_type()

        def lookup():
            results = renamer.tmdb_search_multi(token, query, language=language)
            best = renamer.pick_best(results, media_type=media_type, year=int(year) if year.isdecimal() else None)
            cands = best.get("candidates", [])
            return cands or ([best["pick"]] if best.get("pick") else [])

        self._start_lookup(lookup, self._populate, "搜索失败")

    def _on_search_by_id(self):
        raw = self.id_edit.text().strip()
        if not raw.isdecimal():
            return
        media_type = "tv" if self.id_type_combo.currentText() == "电视剧" else "movie"
        token, language = self.token, self.language

        def lookup():
            det = renamer.tmdb_get_details(token, int(raw), media_type, language=language)
            return {"tmdbid": det["tmdbid"], "media_type": det["media_type"], "title_cn": det["title_cn"],
                    "original_title": det.get("original_title") or "", "year": det.get("year") or ""}

        def apply(cand):
            self._populate([cand])
            self.result_list.setCurrentRow(0)

        self._start_lookup(lookup, apply, "查询失败")

    def get_selected(self):
        it = self.result_list.currentItem()
        return it.data(Qt.UserRole) if it else None


# ── UI helpers ────────────────────────────────────────────────────────────────

class ThemedStyle(QObject):
    def __init__(self, widget):
        super().__init__(widget)
        qconfig.themeChangedFinished.connect(self.apply)

    def apply(self):
        self.parent().setStyleSheet(self.dark if isDarkTheme() else self.light)


def themed_style(widget, light, dark):
    if not hasattr(widget, "_pianjian_style"):
        widget._pianjian_style = ThemedStyle(widget)
    style = widget._pianjian_style
    style.light, style.dark = light, dark
    style.apply()


def styled_label(parent, text, *, size=13, weight=400, light="#182836", dark="#eef5fa"):
    label = QLabel(text, parent)
    themed_style(label, *(f"QLabel {{ color: {color}; font-size: {size}px; font-weight: {weight}; }}"
                          for color in (light, dark)))
    return label


def panel_style(widget, name, light, dark):
    widget.setObjectName(name)
    widget.setAttribute(Qt.WA_StyledBackground, True)
    themed_style(widget, *(f"#{name} {{ {style} }}" for style in (light, dark)))


def step_badge(parent, number: str, title: str):
    """A compact step indicator: teal pill with number + bold title beside it."""
    row = QWidget(parent)
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)

    badge = QLabel(number, row)
    badge.setFixedSize(24, 24)
    badge.setAlignment(Qt.AlignCenter)
    themed_style(
        badge,
        "QLabel { background: #008579; color: #fff; font-size: 11px; font-weight: 700;"
        " border-radius: 12px; }",
        "QLabel { background: #00a896; color: #fff; font-size: 11px; font-weight: 700;"
        " border-radius: 12px; }",
    )

    lbl = styled_label(row, title, size=14, weight=600)
    layout.addWidget(badge)
    layout.addWidget(lbl)
    layout.addStretch()
    return row


def archive_panel(parent, name):
    """White/dark card with a 3 px teal top-accent border and rounded corners."""
    panel = QWidget(parent)
    panel.setObjectName(name)
    panel.setAttribute(Qt.WA_StyledBackground, True)
    themed_style(
        panel,
        f"#{name} {{ background: #ffffff; border: 1px solid #dce5ed;"
        f" border-top: 3px solid #008579; border-radius: 12px; }}",
        f"#{name} {{ background: #1a2532; border: 1px solid #2d3d4d;"
        f" border-top: 3px solid #00a896; border-radius: 12px; }}",
    )
    body = QVBoxLayout(panel)
    body.setContentsMargins(16, 14, 16, 14)
    body.setSpacing(10)
    return panel, body


class WorkbenchBanner(QWidget):
    """Compact film-strip masthead drawn at native resolution, with no image dependency."""

    def __init__(self, parent, title="影视重命名工作台",
                 subtitle="批量识别电影与剧集，先核对新文件名，再改名归档。"):
        super().__init__(parent)
        self.setFixedHeight(120)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 16, 28, 16)
        layout.setSpacing(5)
        layout.addStretch()

        eyebrow = styled_label(self, "P I A N J I A N   /   片鉴", size=11, weight=700,
                               light="#7ae1d7", dark="#7ae1d7")
        # letter-spacing approximation via stylesheet
        eyebrow.setStyleSheet(eyebrow.styleSheet() + " letter-spacing: 1.5px;")
        layout.addWidget(eyebrow)
        layout.addWidget(styled_label(self, title, size=28, weight=800,
                                      light="#f6fbff", dark="#f6fbff"))
        layout.addWidget(styled_label(self, subtitle, size=12,
                                      light="#bacfdc", dark="#bacfdc"))
        layout.addStretch()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0,    QColor("#0d1e30"))
        gradient.setColorAt(0.55, QColor("#0f2a3c"))
        gradient.setColorAt(1,    QColor("#0c3d47"))
        painter.setBrush(gradient)
        painter.setPen(QPen(QColor("#1e4258"), 1))
        painter.drawRoundedRect(bounds, 14, 14)

        if self.width() < 570:
            return

        # decorative film-strip ornament (top-right)
        painter.save()
        painter.translate(self.width() - 170, 56)
        painter.rotate(-10)
        painter.setBrush(QColor(115, 222, 209, 14))
        painter.setPen(QPen(QColor(128, 229, 214, 60), 1))
        painter.drawRoundedRect(QRectF(-116, -38, 268, 76), 9, 9)
        for x in range(-106, 144, 17):
            for y in (-31, 25):
                painter.drawRoundedRect(QRectF(x, y, 9, 6), 2, 2)
        for x in (-105, -18, 69):
            painter.drawRoundedRect(QRectF(x, -17, 78, 34), 4, 4)
        painter.setPen(QPen(QColor("#7ae1d7"), 2.5))
        painter.drawLine(0, -5, 34, -5)
        painter.drawLine(0,  5, 22,  5)
        painter.restore()


def page_heading(parent, title, description):
    heading = QWidget(parent)
    layout = QVBoxLayout(heading)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    label = StrongBodyLabel(title, heading)
    setCustomStyleSheet(label, "QLabel { font-size: 25px; font-weight: 700; color: #182836; }",
                        "QLabel { font-size: 25px; font-weight: 700; color: #eff6fa; }")
    font = label.font()
    font.setPixelSize(24)
    font.setBold(True)
    label.setFont(font)
    layout.addWidget(label)
    caption = CaptionLabel(description, heading)
    caption.setWordWrap(True)
    layout.addWidget(caption)
    return heading


class MainWindow(FluentWindow):
    def __init__(self):
        super().__init__()
        self.setMicaEffectEnabled(False)
        self.setCustomBackgroundColor('#e9eef3', '#101820')
        self.config = Config()
        setThemeColor("#008579")
        self._apply_theme()
        self._updateBackgroundColor()
        qconfig.themeChangedFinished.connect(self._updateBackgroundColor)
        self.setWindowTitle(f"{APP_NAME} - 影视重命名助手")
        self.resize(1240, 800)
        self.setMinimumSize(880, 630)
        self._init_navigation()

    def _apply_theme(self):
        theme = self.config.get("theme")
        setTheme({"Dark": Theme.DARK, "Light": Theme.LIGHT}.get(theme, Theme.AUTO))

    def _init_navigation(self):
        self.navigationInterface.setExpandWidth(180)
        self.home = HomeInterface(self)
        self.settings = SettingsInterface(self)
        self.history = HistoryInterface(self)
        self.log_page = LogInterface(self)
        self.about = AboutInterface(self)

        self.home.setObjectName("homeInterface")
        self.settings.setObjectName("settingsInterface")
        self.history.setObjectName("historyInterface")
        self.log_page.setObjectName("logInterface")
        self.about.setObjectName("aboutInterface")

        self.addSubInterface(self.home, FluentIcon.HOME, "工作台")
        self.addSubInterface(self.history, FluentIcon.HISTORY, "历史记录")
        self.addSubInterface(self.log_page, FluentIcon.DOCUMENT, "日志")
        self.addSubInterface(self.settings, FluentIcon.SETTING, "设置", position=NavigationItemPosition.BOTTOM)
        self.addSubInterface(self.about, FluentIcon.INFO, "关于", position=NavigationItemPosition.BOTTOM)
        self.stackedWidget.setObjectName("renamerPageSurface")
        setCustomStyleSheet(self.stackedWidget,
                            "#renamerPageSurface { background-color: #f2f5f8; }",
                            "#renamerPageSurface { background-color: #151e28; }")

    def notify(self, level, title, content, parent=None):
        target = parent or self
        fn = {"success": InfoBar.success, "warning": InfoBar.warning,
              "error": InfoBar.error, "info": InfoBar.info}.get(level, InfoBar.info)
        fn(title=title, content=content, parent=target, duration=2500, position=InfoBarPosition.TOP_RIGHT)

    def log(self, msg, level="INFO", *, refresh=True, details=()):
        path = Path(self.config.get("app_log_path"))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                record = f"[{stamp}] [{level}] {renamer.redact_log(msg)}\n"
                if details:
                    record += "  操作明细：\n"
                    record += "".join(f"    {line}\n" for item in details
                                      for line in renamer.redact_log(item).splitlines())
                f.write(record)
        except Exception:
            pass
        if refresh and hasattr(self, "log_page"):
            self.log_page.refresh()

    def log_error(self, e):
        self.log(traceback.format_exc(), level="ERROR")


class LogIssues:
    def __init__(self):
        self.groups = {}

    def add(self, level, reason, example=""):
        key = (level, renamer.redact_log(reason))
        count, first = self.groups.get(key, (0, example))
        self.groups[key] = (count + 1, first)

    def write(self, log, action):
        for (level, reason), (count, example) in self.groups.items():
            detail = f"（示例：{example}）" if example else ""
            log(f"{action}：{reason}；{count} 条{detail}", level, refresh=False)


class CellPreviewDialog(OwnerModal):
    pass


class BatchTable(TableWidget):
    class SelectionDelegate(TableItemDelegate):
        def initStyleOption(self, option, index):
            super().initStyleOption(option, index)
            # Keep keyboard focus in the view without painting native item outlines.
            option.state &= ~(QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_HasFocus
                              | QStyle.StateFlag.State_MouseOver)

        def _drawBackground(self, painter, option, index):
            if index.row() in self.selectedRows:
                painter.setBrush(QColor("#24464a" if isDarkTheme() else "#e8f5f2"))
            super()._drawBackground(painter, option, index)

    def __init__(self, parent):
        super().__init__(parent)
        self.setItemDelegate(self.SelectionDelegate(self))
        # QFluentWidgets normally syncs its row cache on mouse release.
        self.selectionModel().selectionChanged.connect(lambda *_: self.updateSelectedRows())


class HomeInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        self.win = main_window
        self.plan = []
        self.selected_files = []
        self._recognition_display = ("", "", "")
        self._preview_source = None
        self._preview_controls = None
        self._batch = None
        self._pending_batch = None
        self._batch_label = ""
        self._batch_latest = None
        self._batch_user_canceled = False
        self._batch_timer = QTimer(self)
        self._batch_timer.setInterval(35)
        self._batch_timer.timeout.connect(self._poll_batch)
        self._init_ui()
        self.folder_edit.textEdited.connect(self._on_directory_edited)
        for field in (self.name_edit, self.year_edit, self.season_spin, self.offset_spin, self.suffix_edit):
            field.editingFinished.connect(self._preview_if_edited)

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 12, 20, 12)
        layout.setSpacing(8)
        layout.addWidget(styled_label(self, "影视重命名工作台", size=21, weight=700))

        self._import_card = QWidget(self)
        self._style_import_card(False)
        tb_row = QHBoxLayout(self._import_card)
        tb_row.setContentsMargins(12, 7, 12, 7)
        tb_row.addWidget(styled_label(self._import_card, "素材", size=12, weight=600))
        tb_row.setSpacing(8)
        toolbar = self._import_card
        self.folder_edit = LineEdit(toolbar)
        self.folder_edit.setPlaceholderText("拖入视频或文件夹，或在这里输入路径")
        tb_row.addWidget(self.folder_edit, 1)
        browse_btn = PushButton(FluentIcon.FOLDER, "选择文件夹", toolbar)
        browse_btn.clicked.connect(self._on_select_folder)
        files_btn = PushButton(FluentIcon.DOCUMENT, "选择文件", toolbar)
        files_btn.clicked.connect(self._on_select_files)
        self.refresh_btn = PushButton(FluentIcon.SYNC, "刷新", toolbar)
        self.refresh_btn.clicked.connect(self._refresh_batch)
        self.preview_btn = PushButton(FluentIcon.VIEW, "预览", toolbar)
        self.preview_btn.setToolTip("重新计算新文件名，不改动文件")
        self.preview_btn.clicked.connect(self._on_preview)
        self.apply_btn = PrimaryPushButton(FluentIcon.EDIT, "执行重命名", toolbar)
        self.apply_btn.setMinimumWidth(120)
        self.apply_btn.clicked.connect(self._on_apply)
        self.undo_btn = PushButton(FluentIcon.RETURN, "撤销", toolbar)
        self.undo_btn.clicked.connect(self._on_undo)
        self.cancel_btn = PushButton("取消", toolbar)
        self.cancel_btn.hide()
        self.cancel_btn.clicked.connect(lambda: self._cancel_batch(user=True))

        for btn in (browse_btn, files_btn):
            tb_row.addWidget(btn)
        layout.addWidget(self._import_card)

        fields_card = QWidget(self)
        panel_style(fields_card, "workbenchFields",
                    "background: #fff; border: 1px solid #dce5ed; border-radius: 12px;",
                    "background: #1a2532; border: 1px solid #2d3d4d; border-radius: 12px;")
        fc_layout = QHBoxLayout(fields_card)
        fc_layout.setContentsMargins(14, 10, 14, 12)
        fc_layout.setSpacing(8)
        fc_layout.setAlignment(Qt.AlignBottom)

        self.name_edit = LineEdit(fields_card)
        self.name_edit.setPlaceholderText("自动识别，可手动修正")
        self.year_edit = LineEdit(fields_card)
        self.year_edit.setPlaceholderText("2024")
        self.year_edit.setFixedWidth(66)
        self.season_spin = LineEdit(fields_card)
        self.season_spin.setPlaceholderText("0")
        self.season_spin.setFixedWidth(62)
        self.offset_spin = LineEdit(fields_card)
        self.offset_spin.setPlaceholderText("0")
        self.offset_spin.setFixedWidth(76)
        self.suffix_edit = LineEdit(fields_card)
        self.suffix_edit.setPlaceholderText("-SQFY")
        self.suffix_edit.setToolTip("替换原发布组；留空保留原发布组")
        self.suffix_edit.setText(self.win.config.get("suffix"))
        self.suffix_edit.editingFinished.connect(self._on_suffix_saved)
        self.search_btn = PushButton(FluentIcon.SEARCH, "搜索TMDB", fields_card)
        self.search_btn.setMinimumWidth(102)
        self.batch_btn = PushButton("批量搜索", fields_card)
        self.batch_btn.setFixedWidth(80)
        self.search_btn.clicked.connect(self._on_search_tmdb)
        self.batch_btn.clicked.connect(self._on_batch_search)

        for label, field, stretch in (("影视名称", self.name_edit, 3), ("年份", self.year_edit, 0),
                                      ("季数", self.season_spin, 0), ("集数偏移", self.offset_spin, 0),
                                      ("发布组", self.suffix_edit, 1)):
            column = QVBoxLayout()
            column.setSpacing(5)
            caption = styled_label(fields_card, label, size=11, weight=600,
                                   light="#506779", dark="#a7b9ca")
            caption.setBuddy(field)
            column.addWidget(caption)
            column.addWidget(field)
            fc_layout.addLayout(column, stretch)
        fc_layout.addWidget(self.search_btn, 0, Qt.AlignBottom)
        fc_layout.addWidget(self.batch_btn, 0, Qt.AlignBottom)
        layout.addWidget(fields_card)

        results = QWidget(self)
        panel_style(results, "workbenchResults",
                    "background: #fff; border: 1px solid #dce5ed; border-radius: 12px;",
                    "background: #1a2532; border: 1px solid #2d3d4d; border-radius: 12px;")
        preview_layout = QVBoxLayout(results)
        preview_layout.setContentsMargins(10, 8, 10, 8)
        preview_layout.setSpacing(6)
        preview_tools = QHBoxLayout()
        preview_tools.addWidget(styled_label(results, "归档预览", size=17, weight=700))
        self.row_count = styled_label(results, "0 个文件", size=11, weight=600,
                                      light="#00756b", dark="#81ddd0")
        preview_tools.addWidget(self.row_count)
        preview_tools.addStretch()
        preview_tools.addWidget(self.refresh_btn)
        preview_tools.addWidget(self.preview_btn)
        preview_layout.addLayout(preview_tools)

        self.progress = QProgressBar(self)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        themed_style(self.progress,
                     "QProgressBar { background: #e3ecf2; border: 0; border-radius: 1px; }"
                     " QProgressBar::chunk { background: #008579; border-radius: 1px; }",
                     "QProgressBar { background: #22303e; border: 0; border-radius: 1px; }"
                     " QProgressBar::chunk { background: #00a896; border-radius: 1px; }")
        self.progress.hide()
        preview_layout.addWidget(self.progress)

        # ── 表格 ───────────────────────────────────────────────────
        self.table = BatchTable(self)
        self.table.setColumnCount(7)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setHorizontalHeaderLabels(["原文件名", "集数", "来源", "视频编码", "音频", "新文件名", "改名进度"])
        header = self.table.horizontalHeader()
        header.setFixedHeight(35)
        themed_style(self.table.verticalHeader(),
                     "QHeaderView, QHeaderView::section { background: #f4f7f9; color: #526779; border: 0; }",
                     "QHeaderView, QHeaderView::section { background: #1e2b39; color: #a7b9ca; border: 0; }")
        header.setMinimumSectionSize(50)
        themed_style(header,
                     "QHeaderView::section { background: #f4f7f9; color: #6b7f8e; border: 0;"
                     " border-bottom: 1px solid #dde4ea; font-size: 12px; font-weight: 600;"
                     " padding-left: 8px; }",
                     "QHeaderView::section { background: #1e2b39; color: #8fa0b0; border: 0;"
                     " border-bottom: 1px solid #2d3d4d; font-size: 12px; font-weight: 600;"
                     " padding-left: 8px; }")
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.Stretch)
        header.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.cellDoubleClicked.connect(self._preview_single_video)
        themed_style(self.table,
                     "QTableView { background: #ffffff; border: 1px solid #e0e6ec; outline: 0;"
                     " border-radius: 8px; alternate-background-color: #f4f7fa; selection-background-color: transparent; }"
                     " QTableView::item { padding-left: 8px; border: 0; }",
                     "QTableView { background: #151e28; border: 1px solid #2d3d4d; outline: 0;"
                     " border-radius: 8px; alternate-background-color: #1b2735; selection-background-color: transparent; }"
                     " QTableView::item { padding-left: 8px; border: 0; }"
                     " QTableCornerButton::section { background: #1e2b39; border: 0; }")

        # stacked: table + empty state
        stack_widget = QWidget(self)
        body = QStackedLayout(stack_widget)
        body.addWidget(self.table)

        empty = QWidget(self)
        empty_layout = QVBoxLayout(empty)
        empty_layout.setSpacing(6)
        empty_layout.addStretch()
        marker = styled_label(empty, "▷", size=22, weight=600, light="#00786d", dark="#83e0d3")
        marker.setFixedSize(40, 40)
        marker.setAlignment(Qt.AlignCenter)
        panel_style(marker, "emptyMarker",
                    "font-size: 22px; color: #00786d; background: #e5f5f2; border-radius: 11px;",
                    "font-size: 22px; color: #83e0d3; background: #223f45; border-radius: 11px;")
        empty_layout.addWidget(marker, 0, Qt.AlignHCenter)
        empty_layout.addWidget(styled_label(empty, "暂无文件", size=15, weight=600), 0, Qt.AlignHCenter)
        empty_layout.addWidget(styled_label(empty, "拖入视频或文件夹，或使用上方按钮选择。",
                                            size=12, light="#6b7f8e", dark="#8fa0b0"), 0, Qt.AlignHCenter)
        empty_layout.addStretch()
        body.addWidget(empty)

        def sync_preview():
            count = self.table.rowCount()
            self.row_count.setText(f"{count} 个文件")
            body.setCurrentWidget(self.table if count else empty)

        self.table.model().rowsInserted.connect(sync_preview)
        self.table.model().rowsRemoved.connect(sync_preview)
        sync_preview()

        preview_layout.addWidget(stack_widget, 1)
        preview_layout.addWidget(styled_label(results, "双击查看完整内容 · 右键编辑或调整集数",
                                             size=11, light="#506779", dark="#a7b9ca"))
        layout.addWidget(results, 1)

        status_bar = QWidget(self)
        panel_style(status_bar, "workbenchStatus",
                    "background: #e7eef4; border: 1px solid #dce5ed; border-radius: 10px;",
                    "background: #1b2937; border: 1px solid #2d3d4d; border-radius: 10px;")
        sb_row = QHBoxLayout(status_bar)
        sb_row.setContentsMargins(12, 7, 10, 7)
        sb_row.setSpacing(8)
        sb_row.addWidget(styled_label(status_bar, "状态", size=12, weight=600))
        self.status_label = styled_label(status_bar, "就绪", size=12, light="#456074", dark="#a7b9ca")
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        sb_row.addWidget(self.status_label, 1)
        sb_row.addWidget(self.cancel_btn)
        self.cancel_btn.hide()
        sb_row.addWidget(self.undo_btn)
        self.apply_btn.setText("改名并归档")
        sb_row.addWidget(self.apply_btn)
        layout.addWidget(status_bar)

        self.setAcceptDrops(True)

    def _style_import_card(self, dragging):
        panel_style(self._import_card, "importPanel",
                    "background: #e9f8f5; border: 1px dashed #008579; border-radius: 8px;" if dragging else
                    "background: #ffffff; border: 1px solid #e0e6ec; border-radius: 8px;",
                    "background: #203c42; border: 1px dashed #61cabd; border-radius: 8px;" if dragging else
                    "background: #1a2532; border: 1px solid #2d3d4d; border-radius: 8px;")

        cfg = self.win.config
        if cfg.get("proxy_enabled"):
            os.environ["HTTP_PROXY"] = "http://" + cfg.get("proxy_host")
            os.environ["HTTPS_PROXY"] = "http://" + cfg.get("proxy_host")
        else:
            os.environ.pop("HTTP_PROXY", None)
            os.environ.pop("HTTPS_PROXY", None)

    def _apply_proxy(self):
        cfg = self.win.config
        if cfg.get("proxy_enabled"):
            os.environ["HTTP_PROXY"] = "http://" + cfg.get("proxy_host")
            os.environ["HTTPS_PROXY"] = "http://" + cfg.get("proxy_host")
        else:
            os.environ.pop("HTTP_PROXY", None)
            os.environ.pop("HTTPS_PROXY", None)

    def _token(self):
        return self.win.config.get("tmdb_api_key").strip() or None

    def _on_suffix_saved(self):
        self.win.config.set("suffix", self.suffix_edit.text().strip())

    def _on_select_folder(self):
        path = QFileDialog.getExistingDirectory(self, "选择视频文件夹", self.win.config.get("default_folder") or str(Path.home()))
        if path:
            self.win.config.set("default_folder", path)
            self._import_selection(folder=path)

    def _on_select_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择视频文件", self.win.config.get("default_folder") or str(Path.home()),
                                                "视频文件 (*.mkv *.mp4 *.avi *.ts *.m2ts *.mov *.wmv *.webm *.flv);;所有文件 (*)")
        if files:
            self._import_selection(files=files)

    def _clear_batch(self):
        self._cancel_batch()
        self.plan = []
        self._preview_source = None
        self.table.setRowCount(0)
        self.offset_spin.clear()
        self._smart_prefill()

    def _on_directory_edited(self):
        self.selected_files = []
        self._clear_batch()
        self.status_label.setText("目录已修改，请预览")

    def _import_selection(self, *, folder="", files=()):
        self._clear_batch()
        self.selected_files = list(files)
        self.folder_edit.setText(f"已选择 {len(files)} 个文件" if files else folder)
        self._on_preview()

    def _preview_if_edited(self):
        if self.plan and self._preview_source == self._source_key() and self._preview_controls != self._control_values():
            self._on_preview()

    def _source_key(self):
        return tuple(self.selected_files), self.folder_edit.text().strip()

    def _refresh_batch(self):
        self._clear_batch()
        self._on_preview()

    def _cancel_batch(self, *, user=False):
        self._pending_batch = None
        if self._batch is not None:
            self._batch_user_canceled |= user and not self._batch[0].done()
            self._batch[1].set()
            self.status_label.setText("已取消，等待当前操作结束")
            self.cancel_btn.hide()

    def _start_batch(self, work, done, label="后台任务"):
        if self._batch is not None:
            self._batch[1].set()
            self._pending_batch = (work, done, label)
            self.cancel_btn.show()
            return
        future, stop, progress = Future(), Event(), SimpleQueue()
        self._batch = (future, stop, progress, done)
        self._batch_label = label
        self._batch_latest = None
        self._batch_user_canceled = False
        self.progress.setRange(0, 0)
        self.progress.show()
        self.cancel_btn.show()
        self.apply_btn.setEnabled(False)
        self._batch_timer.start()

        def run():
            try:
                future.set_result(work(stop.is_set, lambda *value: progress.put(value)))
            except Exception as exc:
                future.set_exception(exc)

        Thread(target=run, daemon=True).start()

    def _poll_batch(self):
        if self._batch is None:
            return
        future, stop, progress, done = self._batch
        latest = None
        for _ in range(128):
            try:
                latest = progress.get_nowait()
            except Empty:
                break
        if latest:
            self._batch_latest = latest
        if latest and not stop.is_set():
            index, total, name = latest
            self.progress.setRange(0, total)
            self.progress.setValue(index)
            self.status_label.setText(f"处理中 {index}/{total}：{name}")
        if not future.done():
            return
        self._batch = None
        self._batch_timer.stop()
        self.progress.hide()
        self.cancel_btn.hide()
        self.apply_btn.setEnabled(True)
        pending, self._pending_batch = self._pending_batch, None
        if self._batch_user_canceled:
            if self._batch_latest:
                index, total, _ = self._batch_latest
                progress_note = f"处理至第 {index}/{total} 项"
            else:
                progress_note = "尚未处理文件"
            self.win.log(f"{self._batch_label}已取消：{progress_note}")
        if pending:
            self._start_batch(*pending)
        elif not stop.is_set():
            try:
                done(future.result())
            except Exception as exc:
                self.win.log_error(exc)
                self.status_label.setText("后台任务失败")
                self.win.notify("error", "后台任务失败", renamer.redact_log(exc), self)

    def _on_preview(self):
        self.win.config.set("suffix", self.suffix_edit.text().strip())
        key = self._source_key()
        if key == self._preview_source:
            if self._batch is None:
                self._finish_preview(self.plan)
            return
        files, folder = key
        if not files and not folder:
            return
        self._apply_proxy()
        cfg = self.win.config
        renamer.CACHE_ENABLED = bool(cfg.get("enable_tmdb_cache"))
        renamer.CACHE_HOURS = int(cfg.get("tmdb_cache_hours") or 72)
        args = (folder, cfg.get("rules_path"), cfg.get("options_path"))
        opts = dict(token=self._token(), engine=cfg.get("analyze_engine") or "ffprobe",
                    mediainfo_path=cfg.get("mediainfo_path") or None,
                    ffprobe_path=cfg.get("ffprobe_path") or None, files=files or None)
        started = time.perf_counter()

        def finish(plan):
            if self._source_key() == key:
                self._preview_source = key
                self._finish_preview(plan, started=started)

        self._start_batch(
            lambda cancel, progress: renamer.plan_renames(*args, **opts, canceled=cancel, progress=progress),
            finish, "扫描预览")
        self.status_label.setText("正在扫描并搜索 TMDB…")

    def _finish_preview(self, plan, *, started=None):
        if started is None:
            started = time.perf_counter()
        self.plan = plan
        for item in self.plan:
            if "parsed" in item:
                parsed = dict(item["parsed"])
                parsed.setdefault("_orig_episode", parsed.get("episode"))
                item["parsed"] = parsed
        self.progress.setVisible(False)
        self._apply_overrides()
        self._apply_blu_ray_inference()
        self._smart_prefill()
        self._preview_controls = self._control_values()
        self._fill_table(self.plan)
        conflicts = renamer.batch_conflicts(self.plan)
        ok = sum(1 for row, p in enumerate(self.plan) if "error" not in p and not p.get("naming_error") and row not in conflicts)
        self.status_label.setText(f"预览完成：{ok}/{len(self.plan)} 个可重命名")
        self.win.notify("success", "预览完成", f"{ok}/{len(self.plan)} 个文件", self)
        issues = LogIssues()
        unmatched = 0
        for row, item in enumerate(self.plan):
            source = Path(item["old"]).name
            if "error" in item:
                issues.add("ERROR", item["error"], source)
                continue
            status = item.get("status", "")
            unmatched += status in ("manual", "not_found")
            if status.startswith("error:"):
                issues.add("ERROR", f"TMDB 查询失败：{status.partition(':')[2].strip()}", source)
            if reason := item.get("naming_error") or conflicts.get(row):
                issues.add("WARNING", reason, source)
        issues.write(self.win.log, "预览")
        rows = []
        for index, item in enumerate(self.plan):
            reason = item.get("error") or item.get("naming_error") or conflicts.get(index)
            if reason:
                rows.append(f"需处理：{item['old']}；{reason}")
            else:
                rows.append(f"待改名：{item['old']} → {item['new']}")
                rows.extend(f"联动字幕：{sub['old']} → {sub['new']}" for sub in item.get("subs", ()))
        self.win.log(f"预览完成：共 {len(self.plan)} 个文件，可执行 {ok}，需处理 {len(self.plan) - ok}，"
                     f"TMDB 未确定 {unmatched}，耗时 {time.perf_counter() - started:.2f} 秒",
                     details=rows)

    def _apply_overrides(self):
        name = self.name_edit.text().strip()
        year = self.year_edit.text().strip()
        season = self.season_spin.text().strip()
        offset = self.offset_spin.text().strip()
        displayed = getattr(self, "_recognition_display", ("", "", ""))
        name, year, season = (value if value != shown else "" for value, shown in zip((name, year, season), displayed))
        for item in self.plan:
            if "error" in item or "parsed" not in item:
                continue
            parsed = dict(item["parsed"])
            if name:
                item["title_cn"] = name
                item["explicit_retitle"] = True
            if year.isdigit():
                parsed["year"] = parsed["override_year"] = int(year)
            if season.lstrip("-").isdigit():
                parsed["season"] = int(season)
            if re.fullmatch(r"-?[0-9]+", offset) and parsed.get("_orig_episode", parsed.get("episode")) is not None:
                parsed["episode"] = int(parsed.get("_orig_episode", parsed.get("episode"))) + int(offset)
            item["parsed"] = parsed
            self._rerender_item(item)

    def _fill_table(self, plan):
        self.table.setRowCount(0)
        self.table.setRowCount(len(plan))
        conflicts = renamer.batch_conflicts(plan)
        # status colour tokens (light / dark)
        STATUS_COLORS = {
            "已改名":   ("#d1f4ee", "#1a3d36"),
            "待改名":   (None,      None),
            "命名冲突": ("#fff3e0", "#3a2a10"),
            "预览失败": ("#fdecea", "#3a1a1a"),
        }
        for row, item in enumerate(plan):
            if "error" in item:
                self.table.setItem(row, 0, QTableWidgetItem(Path(item["old"]).name))
                self.table.setItem(row, 5, QTableWidgetItem(""))
                status = QTableWidgetItem("预览失败")
                status.setToolTip(renamer.redact_log(item["error"]))
                status.setForeground(QColor("#c0392b" if not isDarkTheme() else "#ff9da8"))
                self.table.setItem(row, 6, status)
                continue
            parsed = item.get("parsed", {})
            probed = item.get("probed", {})
            ep = ""
            if parsed.get("season") is not None and parsed.get("episode") is not None:
                ep = f"S{int(parsed['season']):02d}E{int(parsed['episode']):02d}"
            elif parsed.get("episode") is not None:
                ep = f"E{int(parsed['episode']):02d}"
            src = renamer.fmt_resource_type(parsed.get("source"))
            vid = renamer.fmt_video_codec(probed.get("video_codec_raw"), parsed.get("original_name", ""))
            aud = renamer.fmt_audio_codec(probed.get("audio_codec_raw"), probed.get("audio_profile"), probed.get("audio_channels"))
            self.table.setItem(row, 0, QTableWidgetItem(Path(item["old"]).name))
            self.table.setItem(row, 1, QTableWidgetItem(ep))
            self.table.setItem(row, 2, QTableWidgetItem(src))
            self.table.setItem(row, 3, QTableWidgetItem(vid))
            self.table.setItem(row, 4, QTableWidgetItem(aud))
            self.table.item(row, 0).setToolTip(item["old"])
            error = item.get("naming_error")
            destination = QTableWidgetItem("" if error else Path(item["new"]).name)
            destination.setToolTip(error or item["new"])
            self.table.setItem(row, 5, destination)
            reason = error or conflicts.get(row)
            outcome = item.get("rename_outcome", {})
            if outcome.get("new") != self._path_key(item.get("new")):
                outcome = {}
            label = outcome.get("state") or ("预览失败" if error else "命名冲突" if reason else "待改名")
            status = QTableWidgetItem(label)
            status.setToolTip(renamer.redact_log(outcome.get("detail") or reason or label))
            # colour-code the status cell
            dark = isDarkTheme()
            if label.startswith("已改名"):
                status.setForeground(QColor("#007a68" if not dark else "#79e0ce"))
            elif label == "命名冲突":
                status.setForeground(QColor("#9a5800" if not dark else "#ffc87d"))
            elif label == "预览失败":
                status.setForeground(QColor("#c0392b" if not dark else "#ff9da8"))
            self.table.setItem(row, 6, status)

    def _control_values(self):
        return tuple(editor.text().strip() for editor in (self.name_edit, self.year_edit, self.season_spin,
                                                        self.offset_spin, self.suffix_edit))

    def _on_apply(self):
        if self._batch is not None:
            return
        if not self.plan or self._preview_source != self._source_key() or self._preview_controls != self._control_values():
            self.win.notify("warning", "提示", "请先预览", self)
            return
        plan = [dict(item, error=item["naming_error"]) if item.get("naming_error") else item for item in self.plan]
        plan = [item for item in plan if not (
            item.get("rename_outcome", {}).get("new") == self._path_key(item.get("new"))
            and item.get("rename_outcome", {}).get("state", "").startswith("已改名"))]
        if not plan:
            self.win.notify("info", "重命名", "当前列表已改名", self)
            return
        self._run_file_action("重命名", renamer.apply_plan, plan, self.win.config.get("log_path"))

    def _on_undo(self):
        folder = self.folder_edit.text().strip()
        if self.selected_files:
            parents = {Path(file).absolute().parent for file in self.selected_files}
            if len(parents) == 1:
                folder = str(next(iter(parents)))
        search_folder = folder if folder and Path(folder).is_dir() else None
        self._run_file_action("撤销", renamer.undo, self.win.config.get("log_path"), folder=search_folder)

    def _run_file_action(self, action, callback, *args, **kwargs):
        issues = LogIssues()
        batch = ""
        rows = []

        def collect(level, message):
            nonlocal batch
            if match := re.match(r"^(\[[^\]]+\]) (.*)$", message, re.DOTALL):
                batch, message = match.groups()
            if re.match(rf"^{re.escape(action)}结束：", message):
                return
            if level != "INFO" or message.endswith("；成功"):
                rows.append(message)
            if level == "INFO":
                if message.startswith("保存失败回退"):
                    self.win.log(message, refresh=False)
                return
            subject, sep, reason = message.partition("；")
            if sep:
                if reason == "跳过：文件名未变":
                    return
                issues.add(level, reason, subject)
            else:
                issues.add(level, message)

        label = lambda: f"{batch} {action}" if batch else action
        started = time.perf_counter()
        try:
            counts = callback(*args, report=collect, **kwargs)
        except Exception as e:
            issues.write(self.win.log, label())
            self.win.log_error(e)
            self.win.notify("error", f"{action}失败", renamer.redact_log(e), self)
        else:
            outcomes = {(self._path_key(row["old"]), self._path_key(row.get("new"))): row
                        for row in counts.get("outcomes", [])}
            for item in self.plan:
                target = self._path_key(item.get("new"))
                outcome = outcomes.get((self._path_key(item["old"]), target))
                if outcome is not None:
                    item["rename_outcome"] = dict(outcome, new=target)
            self._fill_table(self.plan)
            changed, skipped, failed = (counts[key] for key in ("changed", "skipped", "failed"))
            level = "error" if failed else "warning" if skipped or not changed else "success"
            detail = f"成功 {changed}，跳过 {skipped}，失败 {failed}" if any((changed, skipped, failed)) else "没有文件发生变更"
            self.win.notify(level, f"{action}结果", detail, self)
            self.status_label.setText(f"{action}：{detail}")
            issues.write(self.win.log, label())
            duration = counts.get("elapsed", time.perf_counter() - started)
            self.win.log(f"{label()}结束：成功 {changed}，跳过 {skipped}，失败 {failed}，耗时 {duration:.2f} 秒",
                         refresh=False, details=rows)
        finally:
            self.win.history.refresh()
            self.win.log_page.refresh()

    @staticmethod
    def _path_key(value):
        return os.path.normcase(os.path.abspath(value)) if value else None

    def _smart_prefill(self, items=None):
        rows = [self._recognition_fields(item) for item in (self.plan if items is None else items)
                if "error" not in item and "parsed" in item]
        self._recognition_display = tuple(
            values[0] if len(set(values)) == 1 else "" for values in zip(*rows)
        ) if rows else ("", "", "")
        for editor, value in zip((self.name_edit, self.year_edit, self.season_spin), self._recognition_display):
            editor.setText(value)

    @staticmethod
    def _recognition_fields(item):
        parsed = item.get("parsed", {})
        title = item.get("title_cn") or parsed.get("title") or ""
        year = parsed.get("override_year") or parsed.get("tmdb_year") or parsed.get("year") or ""
        season = parsed.get("season") if renamer.classify_media(parsed, item["old"]) == "tv" else None
        return str(title), str(year), str(season) if season is not None else ""

    def _selected_rows(self):
        return sorted({idx.row() for idx in self.table.selectedIndexes()})

    def _rerender_item(self, item):
        parsed = item.get("parsed", {})
        probed = item.get("probed", {})
        fields = renamer.build_fields(parsed, probed, item.get("title_cn") or "", item.get("tmdbid"),
                                      Path(item["old"]).suffix.lower(), parsed.get("original_name", Path(item["old"]).name))
        group = self.suffix_edit.text().strip().lstrip("-").strip()
        fields.update(en_title=item.get("title_en") or parsed.get("title") or "",
                      channels=probed.get("audio_channels") or "",
                      season=renamer.fmt_episode_part("S", parsed.get("season")),
                      episode=renamer.fmt_episode_part("E", parsed.get("episode")))
        try:
            source = Path(item["old"])
            year = parsed.get("override_year") or parsed.get("tmdb_year") or parsed.get("year")
            media_type = renamer.classify_media(parsed, source)
            season = parsed.get("season")
            if not isinstance(season, int) or season < 0 or media_type != "tv":
                season = None
            config = self.win.config
            kind = "tv" if media_type == "tv" else "movie"
            fields["year"] = year or ""
            if kind == "movie":
                fields.update(season="", episode="", season_episode="")
            new_name = renamer.render_filename(config.get(f"{kind}_file_template") or config.get("template") or renamer.FILE_TPL,
                                               fields, fields["fileExt"], group)
            title_cn = item.get("title_cn") or parsed.get("title") or source.stem
            title_en = item.get("title_en") or title_cn
            title = title_en if config.get("folder_language") == "EN" else title_cn
            fields["releaseGroup"] = group or fields["releaseGroup"]
            repair = {}
            directory = renamer.media_folder(
                source, title, year, item.get("tmdbid") or parsed.get("archive_tmdbid"), title_cn=title_cn, title_en=title_en,
                template=config.get(f"{kind}_folder_template") or config.get("folder_template") or renamer.DEFAULT_FOLDER_TEMPLATE,
                season=season, season_template=config.get("season_template") or renamer.DEFAULT_SEASON_TEMPLATE,
                fields=fields, repair=repair,
                retitle=bool(item.get("explicit_retitle") or (item.get("status") == "matched" and item.get("title_cn"))))
            tagged, existing_id = renamer.archive_tag(source)
            same_archive = tagged is not None and str(existing_id) == str(item.get("tmdbid") or parsed.get("archive_tmdbid"))
            if same_archive and not repair.get("retitle") and (repair or source.parent == tagged and directory != tagged):
                new_name = source.name
                if group:
                    clean_group = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', group).rstrip(' .')
                    if not clean_group:
                        raise ValueError("发布组不能为空")
                    stem = source.stem
                    old_group = parsed.get("release_group")
                    if isinstance(old_group, str) and old_group and stem.casefold().endswith(f"-{old_group}".casefold()):
                        stem = stem[:-(len(old_group) + 1)]
                    if not stem.casefold().endswith(f"-{clean_group}".casefold()) or old_group == clean_group:
                        new_name = f"{stem}-{clean_group}{source.suffix}"
        except (ValueError, OSError) as exc:
            item["naming_error"] = str(exc)
            return
        item.pop("naming_error", None)
        item["folder_repair"] = repair
        new_video = directory / new_name
        item["wrap_folder"] = directory != source.parent
        item["new"] = str(new_video)
        stem_len = len(Path(item["old"]).stem)
        for s in item.get("subs", []):
            s["new"] = str(new_video.with_name(Path(new_name).stem + Path(s["old"]).name[stem_len:]))

    def _apply_source_inference(self):
        token = self._token()
        if not token:
            return
        cache = {}
        for item in self.plan:
            if "error" in item or "parsed" not in item:
                continue
            parsed = item.get("parsed", {})
            if parsed.get("source"):
                continue
            tmdbid = item.get("tmdbid")
            if not tmdbid:
                continue
            mt = "tv" if parsed.get("type") in ("tv", "episode") else "movie"
            if tmdbid not in cache:
                try:
                    det = renamer.tmdb_get_details(token, tmdbid, mt)
                    cache[tmdbid] = infer_source(det.get("networks", []))
                    item["title_en"] = det.get("original_title") or item.get("title_en") or ""
                except Exception:
                    cache[tmdbid] = ""
            src = cache[tmdbid]
            if src:
                parsed = dict(parsed)
                parsed["source"] = src
                item["parsed"] = parsed
                self._rerender_item(item)

    def _apply_blu_ray_inference(self):
        for item in self.plan:
            if "error" in item or "parsed" not in item:
                continue
            parsed = item.get("parsed", {})
            if parsed.get("source"):
                continue
            src = renamer.infer_blu_ray(item.get("probed", {}), parsed)
            if src:
                parsed = dict(parsed)
                parsed["source"] = src
                item["parsed"] = parsed
                self._rerender_item(item)

    def _apply_tmdb_pick(self, item, pick):
        parsed = dict(item.get("parsed", {}))
        parsed["type"] = parsed["matched_type"] = pick["media_type"]
        parsed["tmdb_year"] = pick.get("year")
        parsed.pop("override_year", None)
        item["parsed"] = parsed
        item["title_cn"] = pick.get("title_cn") or ""
        item["title_en"] = pick.get("original_title") or parsed.get("original_name") or parsed.get("title") or ""
        item["tmdbid"] = pick.get("tmdbid")
        item["status"] = "matched"
        self._rerender_item(item)

    def _on_search_tmdb(self):
        token = self._token()
        if not token:
            self.win.notify("warning", "提示", "请先在设置里填 TMDB API Key", self)
            return
        self._apply_proxy()
        selected = self._selected_rows()
        targets = [item for i, item in enumerate(self.plan) if "error" not in item and (not selected or i in selected)]
        if not targets:
            self.win.notify("warning", "提示", "请先导入视频", self)
            return
        titles = {self._recognition_fields(item)[0] for item in targets}
        if len(titles) > 1:
            self.win.notify("warning", "提示", "请选择同一部作品的条目，或使用批量搜索", self)
            return
        title, year, _ = self._recognition_fields(targets[0])
        if not selected:
            title = self.name_edit.text().strip() or title
            year = self.year_edit.text().strip() or year
        dlg = TMDBManualSearchDialog(token, title, year, self.win.config.get("tmdb_language"), self)
        dlg.report_error = lambda exc: self.win.log(f"手动 TMDB 查询失败：{renamer.redact_log(exc)}", "ERROR")
        media_type = renamer.classify_media(targets[0].get("parsed", {}), targets[0]["old"])
        if media_type in ("tv", "movie"):
            dlg.type_combo.setCurrentText("电视剧" if media_type == "tv" else "电影")
        dlg._on_search()  # Start the background lookup before opening the results dialog.
        if dlg.exec():
            pick = dlg.get_selected()
            if pick:
                clean = self._preview_controls == self._control_values()
                for item in targets:
                    self._apply_tmdb_pick(item, pick)
                self._finish_search_preview(targets, clean)
                self._log_tmdb_pick(pick, len(targets))

    def _log_tmdb_pick(self, pick, count):
        title = pick.get("title_cn") or pick.get("title") or "未命名"
        self.win.log(f"手动匹配 TMDB：{title}（ID {pick.get('tmdbid') or '-'}），应用到 {count} 个文件")

    def _finish_search_preview(self, targets, clean):
        self._smart_prefill(targets)
        if clean:
            self._preview_controls = self._control_values()
        self._fill_table(self.plan)

    def _on_batch_search(self):
        if self._batch is not None:
            return
        token = self._token()
        if not token:
            self.win.notify("warning", "提示", "请先在设置里填 TMDB API Key", self)
            return
        self._apply_proxy()
        language = self.win.config.get("tmdb_language") or "zh-CN"
        plan = self.plan
        rows = [(i, dict(row.get('parsed', {}))) for i, row in enumerate(plan) if 'error' not in row]
        if not rows:
            return

        def work(cancel, progress):
            cache, picks, errors = {}, [], []
            for index, (i, parsed) in enumerate(rows, 1):
                if cancel():
                    break
                title = parsed.get('title') or ''
                progress(index, len(rows), title)
                if not title:
                    continue
                if title not in cache:
                    try:
                        cache[title] = renamer.tmdb_search_multi(token, title, language=language)
                    except Exception as exc:
                        cache[title] = []
                        errors.append((title, renamer.redact_log(exc)))
                kind = 'movie' if parsed.get('type') == 'movie' else 'tv'
                best = renamer.pick_best(cache[title], media_type=kind, year=parsed.get('year'))
                if best.get('status') == 'matched':
                    picks.append((i, best['pick']))
            return picks, errors

        def finish(result):
            if self.plan is not plan:
                return
            picks, errors = result
            clean = self._preview_controls == self._control_values()
            changed = []
            for i, pick in picks:
                self._apply_tmdb_pick(plan[i], pick)
                changed.append(plan[i])
            if changed:
                self._finish_search_preview(changed, clean)
            issues = LogIssues()
            for title, msg in errors:
                issues.add("ERROR", f"TMDB 搜索失败：{msg}", title)
            issues.write(self.win.log, "批量搜索")
            self.win.notify("success" if not errors else "warning", "批量搜索完成",
                            f"匹配 {len(picks)} 个，失败 {len(errors)} 个", self)

        self._start_batch(work, finish, "批量搜索")

    def _show_context_menu(self, pos):
        rows = self._selected_rows()
        if not rows:
            return
        menu = QMenu(self)
        if len(rows) == 1:
            menu.addAction("编辑文件信息", lambda: self._edit_video(rows[0]))
            menu.addAction("单独搜索TMDB", lambda: self._search_single_video(rows[0]))
            menu.addAction("单独预览", lambda: self._preview_single_video(rows[0]))
        menu.addAction("批量设置季数", lambda: self._batch_set_season(rows))
        menu.addAction("批量设置集数偏移", lambda: self._batch_set_offset(rows))
        menu.addAction("目标映射 (E?→E?)", lambda: self._batch_map_offset(rows))
        menu.addAction("重置选中偏移", lambda: self._reset_offset(rows))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _edit_video(self, row):
        if not 0 <= row < len(self.plan) or "error" in self.plan[row]:
            return
        item = self.plan[row]
        parsed = dict(item["parsed"])
        dialog = QDialog(self)
        dialog.setWindowTitle("编辑文件信息")
        dialog.setMinimumWidth(460)
        form = QFormLayout(dialog)
        original = LineEdit(dialog)
        original.setText(Path(item['old']).name)
        original.setReadOnly(True)
        form.addRow("原文件", original)
        editors = {}
        keys = (("title_cn", "中文名"), ("title_en", "英文名"), ("year", "年份"),
                ("season", "季数"), ("episode", "集数"))
        for key, label in keys:
            field = LineEdit(dialog)
            current = item.get(key, parsed.get(key))
            field.setText(str(current) if current is not None else "")
            form.addRow(label, field)
            editors[key] = field
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, parent=dialog)
        form.addRow(buttons)
        buttons.rejected.connect(dialog.reject)

        def confirm():
            values = {key: field.text().strip() for key, field in editors.items()}
            if not any(values[k] for k in ("title_cn", "title_en")):
                QMessageBox.warning(dialog, "无法保存", "中文名和英文名不能同时为空")
                return
            for key in ("year", "season", "episode"):
                raw = values[key]
                if raw and (not raw.isascii() or not raw.isdecimal() or len(raw) > 4 or (key == "year" and len(raw) != 4)):
                    QMessageBox.warning(dialog, "无法保存", "年份请填 4 位数字；季数和集数请填非负整数，或留空")
                    return
                parsed[key] = int(raw) if raw else None
            parsed["_orig_episode"] = parsed["episode"]
            item.update(parsed=parsed, title_cn=values["title_cn"] or values["title_en"],
                        title_en=values["title_en"], status="手动编辑")
            self._rerender_item(item)
            self._fill_table(self.plan)
            if error := item.get("naming_error"):
                self.win.log(f"单条编辑无法生成文件名：{Path(item['old']).name}；{error}", "WARNING")
            dialog.accept()

        buttons.accepted.connect(confirm)
        exec_owned_dialog(dialog, self)

    def _search_single_video(self, row):
        if row < 0 or row >= len(self.plan):
            return
        item = self.plan[row]
        if "error" in item:
            return
        token = self._token()
        if not token:
            self.win.notify("warning", "提示", "请先设置 TMDB API Key", self)
            return
        parsed = item.get("parsed", {})
        query = parsed.get("title") or self.name_edit.text().strip()
        self._apply_proxy()
        try:
            results = renamer.tmdb_search_multi(token, query, language=self.win.config.get("tmdb_language"))
        except Exception as e:
            self.win.log(f"单条 TMDB 搜索失败：{renamer.redact_log(e)}", "ERROR")
            self.win.notify("error", "搜索失败", renamer.redact_log(e), self)
            return
        cands = renamer.pick_best(results, media_type=("movie" if parsed.get("type") == "movie" else "tv"),
                                  year=parsed.get("year")).get("candidates", [])
        if not cands:
            self.win.notify("warning", "未找到", "未找到匹配的剧集", self)
            return
        dlg = TMDBSelectionDialog(cands, self)
        if exec_owned_dialog(dlg, self):
            pick = dlg.get_selected()
            if pick:
                clean = self._preview_controls == self._control_values()
                self._apply_tmdb_pick(item, pick)
                self._finish_search_preview([item], clean)
                self._log_tmdb_pick(pick, 1)

    def _preview_single_video(self, row, column=5):
        if not (0 <= row < len(self.plan) and 0 <= column < self.table.columnCount()):
            return
        item = self.plan[row]
        cell = self.table.item(row, column)
        title = self.table.horizontalHeaderItem(column).text()
        if column == 0:
            text = Path(item["old"]).name
        elif column == 5:
            text = item.get("error") or item.get("naming_error") or (
                Path(item["new"]).name if item.get("new") else "暂未生成")
        else:
            text = cell.text() if cell is not None and cell.text() else "暂无信息"
            if column == 6 and cell is not None and cell.toolTip() and cell.toolTip() != text:
                text += "\n" + cell.toolTip()
        text = renamer.redact_log(text)
        parent = self.window()
        dialog = CellPreviewDialog(parent)
        dialog.widget.setFixedWidth(min(600, max(240, parent.width() - 40)))
        dialog.viewLayout.addWidget(CaptionLabel(f"单元格预览 · 第 {row + 1} 行", dialog.widget))
        dialog.viewLayout.addWidget(StrongBodyLabel(title, dialog.widget))
        field = PlainTextEdit(dialog.widget)
        field.setObjectName("previewFilename")
        field.setReadOnly(True)
        field.setFixedHeight(86 if column in (0, 5, 6) else 52)
        field.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        setCustomStyleSheet(
            field,
            "QPlainTextEdit#previewFilename { background: #f0f5fa; color: #172332; border: 1px solid #d6e1eb; border-radius: 8px; padding: 8px; }",
            "QPlainTextEdit#previewFilename { background: #202631; color: #edf1f7; border: 1px solid #3b495a; border-radius: 8px; padding: 8px; }",
        )
        field.setPlainText(text)
        dialog.viewLayout.addWidget(field)
        dialog.yesButton.setText("复制内容")
        dialog.cancelButton.setText("关闭")
        dialog.yesButton.clicked.disconnect()

        def copy_content():
            QApplication.clipboard().setText(text)
            dialog.yesButton.setText("已复制")

        dialog.yesButton.clicked.connect(copy_content)
        dialog.exec()

    def _batch_set_season(self, rows):
        season, ok = QInputDialog.getInt(self, "批量设置季数", "季数（0=特别篇）", 1, 0, 99)
        if not ok:
            return
        for row in rows:
            if row < len(self.plan) and "parsed" in self.plan[row]:
                parsed = dict(self.plan[row]["parsed"])
                parsed["season"] = season
                self.plan[row]["parsed"] = parsed
                self._rerender_item(self.plan[row])
        self._fill_table(self.plan)

    def _batch_set_offset(self, rows):
        off, ok = QInputDialog.getInt(self, "批量设置集数偏移", "偏移量（正数=增加，负数=减少）", 0, -999, 999)
        if not ok:
            return
        for row in rows:
            if row < len(self.plan) and "parsed" in self.plan[row]:
                parsed = dict(self.plan[row]["parsed"])
                orig = parsed.get("_orig_episode", parsed.get("episode"))
                if orig is not None:
                    parsed["episode"] = int(orig) + off
                self.plan[row]["parsed"] = parsed
                self._rerender_item(self.plan[row])
        self._fill_table(self.plan)

    def _batch_map_offset(self, rows):
        src, ok1 = QInputDialog.getInt(self, "目标映射", "原集数 E", 1, 0, 9999)
        if not ok1:
            return
        dst, ok2 = QInputDialog.getInt(self, "目标映射", "目标集数 E", 1, 0, 9999)
        if not ok2:
            return
        off = dst - src
        for row in rows:
            if row < len(self.plan) and "parsed" in self.plan[row]:
                parsed = dict(self.plan[row]["parsed"])
                orig = parsed.get("_orig_episode", parsed.get("episode"))
                if orig is not None:
                    parsed["episode"] = int(orig) + off
                self.plan[row]["parsed"] = parsed
                self._rerender_item(self.plan[row])
        self._fill_table(self.plan)

    def _reset_offset(self, rows):
        for row in rows:
            if row < len(self.plan) and "parsed" in self.plan[row]:
                parsed = dict(self.plan[row]["parsed"])
                if "_orig_episode" in parsed:
                    parsed["episode"] = parsed["_orig_episode"]
                self.plan[row]["parsed"] = parsed
                self._rerender_item(self.plan[row])
        self._fill_table(self.plan)

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            self._style_import_card(True)
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._style_import_card(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._style_import_card(False)
        urls = [url for url in event.mimeData().urls() if url.isLocalFile()]
        if not urls:
            return
        paths = [u.toLocalFile() for u in urls]
        if Path(paths[0]).is_dir():
            self._import_selection(folder=paths[0])
        else:
            self._import_selection(files=paths)


class SettingsInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        self.win = main_window
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)

        layout.addWidget(page_heading(self, "设置", "调整命名模板、媒体识别和应用外观"))
        scroll = ScrollArea(self)
        content = QWidget()
        sections = QVBoxLayout(content)
        sections.setContentsMargins(0, 0, 10, 2)
        sections.setSpacing(10)
        cards = {}

        def section(title, icon, subtitle):
            outer = QWidget(content)
            panel_style(outer, f"settingsSection{len(cards)}",
                        "background: #fff; border: 1px solid #dce5ed; border-radius: 10px;",
                        "background: #1a2532; border: 1px solid #2d3d4d; border-radius: 10px;")
            cards[title] = outer
            card = QVBoxLayout(outer)
            card.setContentsMargins(16, 12, 16, 14)
            card.setSpacing(12)
            header = QHBoxLayout()
            header.setSpacing(10)
            tile = QWidget(outer)
            tile.setFixedSize(34, 34)
            panel_style(tile, "settingsSectionIcon", "background: #e5f4f2; border-radius: 8px;",
                        "background: #234049; border-radius: 8px;")
            tile_layout = QHBoxLayout(tile)
            tile_layout.setContentsMargins(0, 0, 0, 0)
            glyph = IconWidget(icon, tile)
            glyph.setFixedSize(17, 17)
            tile_layout.addWidget(glyph, 0, Qt.AlignCenter)
            header.addWidget(tile, 0, Qt.AlignVCenter)
            labels = QVBoxLayout()
            labels.setSpacing(2)
            labels.addWidget(styled_label(outer, title, size=15, weight=700))
            detail = styled_label(outer, subtitle, size=12, light="#526779", dark="#a7b9ca")
            detail.setWordWrap(True)
            labels.addWidget(detail)
            header.addLayout(labels, 1)
            card.addLayout(header)

            form = QFormLayout()
            form.setRowWrapPolicy(QFormLayout.WrapLongRows)
            form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
            form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            form.setHorizontalSpacing(14)
            form.setVerticalSpacing(8)
            card.addLayout(form)
            return form

        # ── TMDB 与网络 ───────────────────────────────────────────────────────
        form = section("TMDB 与网络", FluentIcon.GLOBE, "配置在线匹配、代理和查询缓存")
        self.key_edit = PasswordLineEdit(content)
        self.key_edit.setText(self.win.config.get("tmdb_api_key"))
        self.key_edit.setPlaceholderText("TMDB API Key")
        self.lang_combo = ComboBox(content)
        self.lang_combo.addItems(["zh-CN", "zh-TW", "en-US"])
        self.lang_combo.setCurrentText(self.win.config.get("tmdb_language"))
        form.addRow("API Key", self.key_edit)
        form.addRow("搜索语言", self.lang_combo)

        # proxy sub-group
        proxy_group = QWidget(content)
        panel_style(proxy_group, "settingsProxy",
                    "background: #f6f9fb; border: 1px solid #e3eaf0; border-radius: 8px;",
                    "background: #1e2d3d; border: 1px solid #2d3d4d; border-radius: 8px;")
        pg_layout = QFormLayout(proxy_group)
        pg_layout.setContentsMargins(12, 10, 12, 10)
        pg_layout.setSpacing(8)
        pg_layout.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.proxy_switch = SwitchButton(content)
        self.proxy_switch.setChecked(self.win.config.get("proxy_enabled"))
        self.proxy_host = LineEdit(content)
        self.proxy_host.setText(self.win.config.get("proxy_host"))
        pg_layout.addRow("启用代理", self.proxy_switch)
        pg_layout.addRow("代理地址", self.proxy_host)
        form.addRow("网络代理", proxy_group)

        # cache sub-group
        cache_group = QWidget(content)
        panel_style(cache_group, "settingsCache",
                    "background: #f6f9fb; border: 1px solid #e3eaf0; border-radius: 8px;",
                    "background: #1e2d3d; border: 1px solid #2d3d4d; border-radius: 8px;")
        cg_layout = QFormLayout(cache_group)
        cg_layout.setContentsMargins(12, 10, 12, 10)
        cg_layout.setSpacing(8)
        cg_layout.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.cache_switch = SwitchButton(content)
        self.cache_switch.setChecked(self.win.config.get("enable_tmdb_cache"))
        self.cache_hours = LineEdit(content)
        self.cache_hours.setText(str(self.win.config.get("tmdb_cache_hours")))
        self.cache_hours.setPlaceholderText("小时数（如 72）")
        self.cache_hours.setFixedWidth(100)
        cg_layout.addRow("启用缓存", self.cache_switch)
        cg_layout.addRow("有效时长", self.cache_hours)
        form.addRow("TMDB 缓存", cache_group)

        # ── 媒体分析 ──────────────────────────────────────────────────────────
        form = section("媒体分析", FluentIcon.MEDIA, "选择读取视频和音轨信息的分析引擎")
        self.engine_combo = ComboBox(content)
        self.engine_combo.addItems(["ffprobe", "mediainfo"])
        self.engine_combo.setCurrentText(self.win.config.get("analyze_engine"))
        form.addRow("分析引擎", self.engine_combo)
        self.ffprobe_path, self.ffprobe_browse = self._add_engine_path(
            form, content, "ffprobe 路径", "ffprobe_path", "留空从 PATH 自动查找", "程序 (*.exe)")
        self.mediainfo_path, self.mediainfo_browse = self._add_engine_path(
            form, content, "MediaInfo 路径", "mediainfo_path", "留空使用内置库，可指定 CLI 或 DLL", "MediaInfo (*.exe *.dll)")

        # ── 命名与整理 ────────────────────────────────────────────────────────
        form = section("命名与整理", FluentIcon.FOLDER, "设置归档文件夹默认使用的片名语言")
        self.folder_lang_combo = ComboBox(content)
        self.folder_lang_combo.addItems(["CN", "EN"])
        self.folder_lang_combo.setCurrentText(self.win.config.get("folder_language"))
        form.addRow("文件夹片名语言", self.folder_lang_combo)

        self.naming_editors = {}
        self.naming_previews = {}
        self.naming_reset_buttons = {}
        for kind, label, icon, subtitle in (
            ("movie", "电影命名", FluentIcon.MOVIE, "设置电影文件夹和文件名的格式"),
            ("tv", "电视剧命名", FluentIcon.VIDEO, "设置剧集文件名、归档文件夹和季目录"),
        ):
            form = section(label, icon, subtitle)
            file_edit, folder_edit = LineEdit(content), LineEdit(content)
            cfg = self.win.config
            file_edit.setText(cfg.get(f"{kind}_file_template") or cfg.get("template"))
            folder_edit.setText(cfg.get(f"{kind}_folder_template") or cfg.get("folder_template"))
            tags = tuple(t for t in renamer.SHARED_TAGS if kind == "tv" or t not in ("Season", "Episode", "season_episode"))
            if kind == "movie":
                tags += renamer.SYMEDIA_MOVIE_TAGS
            folder_tags = self._add_template_row(form, "文件夹模板", folder_edit, tags)
            file_tags = self._add_template_row(form, "文件名模板", file_edit, (*tags, "ext"))
            self.naming_editors[kind] = (file_edit, folder_edit, file_tags, folder_tags)
            if kind == "tv":
                self.season_template_edit = LineEdit(content)
                self.season_template_edit.setText(cfg.get("season_template") or renamer.DEFAULT_SEASON_TEMPLATE)
                self.season_tags = self._add_template_row(form, "季目录模板", self.season_template_edit, ("season", "season:02d"))
            reset = PushButton(FluentIcon.RETURN, "恢复默认模板", content)
            reset.setToolTip("恢复本区内置模板；保存后生效")
            reset.clicked.connect(lambda _, value=kind: self._reset_naming_template(value))
            self.naming_reset_buttons[kind] = reset

            preview_lbl = self._add_naming_preview(form, content, "路径预览")
            self.naming_previews[kind] = preview_lbl

            actions = QHBoxLayout()
            actions.addWidget(reset)
            actions.addStretch(1)
            form.addRow(actions)

        for file_edit, folder_edit, *_ in self.naming_editors.values():
            file_edit.textChanged.connect(self._update_naming_previews)
            folder_edit.textChanged.connect(self._update_naming_previews)
        self.season_template_edit.textChanged.connect(self._update_naming_previews)
        self.folder_lang_combo.currentTextChanged.connect(self._update_naming_previews)
        self._update_naming_previews()

        # ── 外观 ──────────────────────────────────────────────────────────────
        form = section("外观", FluentIcon.PALETTE, "选择浅色、深色或跟随系统")
        self.theme_combo = ComboBox(content)
        self.theme_combo.addItems(["Auto", "Light", "Dark"])
        self.theme_combo.setCurrentText(self.win.config.get("theme"))
        form.addRow("主题", self.theme_combo)

        # ── 高级设置 ──────────────────────────────────────────────────────────
        form = section("高级设置（文件名识别）", FluentIcon.FILTER, "按需加载自定义识别规则和 GuessIt 配置")
        self.advanced_toggle = PushButton("展开识别规则设置", content)
        self.advanced_toggle.setCheckable(True)
        form.addRow(self.advanced_toggle)
        self.advanced_panel = QWidget(content)
        advanced = QFormLayout(self.advanced_panel)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setSpacing(8)
        advanced.setRowWrapPolicy(QFormLayout.WrapLongRows)
        hint = CaptionLabel("两项均可留空，使用内置识别。自定义规则可锁定 TMDB 条目或修正季集。", self.advanced_panel)
        hint.setWordWrap(True)
        advanced.addRow(hint)
        self.rules_edit, _ = self._add_engine_path(
            advanced, self.advanced_panel, "识别规则", "rules_path", "留空不加载自定义规则", "规则 (*.txt)")
        self.options_edit, _ = self._add_engine_path(
            advanced, self.advanced_panel, "GuessIt 配置", "options_path", "留空使用 GuessIt 默认解析", "YAML (*.yaml *.yml)")
        form.addRow(self.advanced_panel)
        self.advanced_panel.hide()
        self.advanced_toggle.toggled.connect(self._toggle_advanced)

        for title in ("命名与整理", "电影命名", "电视剧命名", "TMDB 与网络",
                      "媒体分析", "外观", "高级设置（文件名识别）"):
            sections.addWidget(cards[title])
        sections.addStretch(1)
        self.proxy_host.setEnabled(self.proxy_switch.isChecked())
        self.proxy_switch.checkedChanged.connect(self.proxy_host.setEnabled)
        self.cache_hours.setEnabled(self.cache_switch.isChecked())
        self.cache_switch.checkedChanged.connect(self.cache_hours.setEnabled)
        self._update_engine_paths(self.engine_combo.currentText())
        self.engine_combo.currentTextChanged.connect(self._update_engine_paths)

        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(ScrollArea.NoFrame)
        self._settings_surfaces = (scroll.viewport(), content)
        self._settings_labels = []
        for form_layout in content.findChildren(QFormLayout):
            for row in range(form_layout.rowCount()):
                item = form_layout.itemAt(row, QFormLayout.LabelRole)
                if item is not None and item.widget() is not None:
                    self._settings_labels.append(item.widget())
        qconfig.themeChangedFinished.connect(self._update_settings_background)
        self._update_settings_background()
        layout.addWidget(scroll, 1)
        save_panel = QWidget(self)
        panel_style(save_panel, "settingsSave",
                    "background: #e9f0f5; border: 1px solid #dce5ed; border-radius: 9px;",
                    "background: #1d2b39; border: 1px solid #2d3d4d; border-radius: 9px;")
        save_layout = QVBoxLayout(save_panel)
        save_layout.setContentsMargins(12, 7, 12, 7)
        footer = QHBoxLayout()
        footer.addWidget(CaptionLabel("模板保存后，重新预览即可应用。", save_panel), 1)
        self.save_btn = PrimaryPushButton(FluentIcon.SAVE, "保存设置", save_panel)
        self.save_btn.clicked.connect(self._on_save)
        footer.addWidget(self.save_btn)
        save_layout.addLayout(footer)
        layout.addWidget(save_panel)

    def _update_settings_background(self):
        dark = isDarkTheme()
        color = QColor("#1a2532" if dark else "#f2f5f8")
        foreground = QColor("#edf1f7" if dark else "#202124")
        for label in self._settings_labels:
            palette = label.palette()
            palette.setColor(label.foregroundRole(), foreground)
            label.setPalette(palette)
        for surface in self._settings_surfaces:
            palette = surface.palette()
            palette.setColor(QPalette.Window, color)
            palette.setColor(QPalette.Base, color)
            surface.setBackgroundRole(QPalette.Window)
            surface.setPalette(palette)
            surface.setAutoFillBackground(True)

    def _toggle_advanced(self, expanded):
        self.advanced_panel.setVisible(expanded)
        self.advanced_toggle.setText("收起文件名识别设置" if expanded else "展开文件名识别设置")

    def _add_engine_path(self, form, parent, label, key, hint, file_filter):
        field = LineEdit(parent)
        field.setText(self.win.config.get(key) or "")
        field.setPlaceholderText(hint)
        field.setClearButtonEnabled(True)
        browse = PushButton("浏览…", parent)

        def choose():
            path, _ = QFileDialog.getOpenFileName(self, f"选择{label}", field.text(), file_filter)
            if path:
                field.setText(path)

        browse.clicked.connect(choose)
        row = QHBoxLayout()
        row.addWidget(field, 1)
        row.addWidget(browse)
        form.addRow(label, row)
        return field, browse

    def _update_engine_paths(self, engine):
        for widget in (self.ffprobe_path, self.ffprobe_browse):
            widget.setEnabled(engine == "ffprobe")
        for widget in (self.mediainfo_path, self.mediainfo_browse):
            widget.setEnabled(engine == "mediainfo")

    @staticmethod
    def _add_naming_preview(form, parent, label):
        value = styled_label(parent, "", size=12, light="#245a58", dark="#a6ddd6")
        value.setTextFormat(Qt.PlainText)
        panel_style(value, "settingsPathPreview",
                    "color: #245a58; background: #edf6f5; border-radius: 7px; padding: 8px; font-size: 12px;",
                    "color: #a6ddd6; background: #20383e; border-radius: 7px; padding: 8px; font-size: 12px;")
        value.setWordWrap(True)
        value.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addRow(label, value)
        return value

    def _add_template_row(self, form, label, editor, tags):
        names = {"title": "片名", "Title_CN": "中文片名", "Title_EN": "英文片名", "Year": "年份",
                 "Season": "季号（S01）", "Episode": "集号（E01）", "season_episode": "季集", "Resolution": "分辨率",
                 "Source": "来源", "Video_Codec": "视频编码", "HDR": "动态范围", "bit_depth": "位深", "fps": "帧率",
                 "Audio_Codec": "音频编码", "Audio": "音频", "Channels": "声道", "Group": "发布组", "tmdbid": "TMDB ID",
                 "year_tag": "带括号年份", "tmdb_tag": "带标记 TMDB ID", "ext": "扩展名", "season": "季号（1）", "season:02d": "两位季号（01）"}
        selector = ComboBox(editor.parentWidget())
        selector.addItem("插入标签…")
        for tag in tags:
            selector.addItem(f"{names.get(tag, tag)}  {{{tag}}}", userData=tag)
        def choose(index):
            if index > 0:
                self._insert_tag(f"{{{selector.itemData(index)}}}", editor)
                selector.setCurrentIndex(0)
        selector.currentIndexChanged.connect(choose)
        row = QHBoxLayout()
        row.addWidget(editor, 1)
        row.addWidget(selector)
        form.addRow(label, row)
        return selector

    def _insert_tag(self, tag, editor):
        editor.insert(tag)
        editor.setFocus()

    def _reset_naming_template(self, kind):
        file_edit, folder_edit, *_ = self.naming_editors[kind]
        file_edit.setText(Config.DEFAULTS["template"])
        folder_edit.setText(Config.DEFAULTS["folder_template"])
        if kind == "tv":
            self.season_template_edit.setText(Config.DEFAULTS["season_template"])

    def _naming_example(self, kind):
        fields = {renamer.TEMPLATE_ALIASES.get(k[1:-1], k[1:-1]): v for k, v in SAMPLE.items()}
        season = None
        if kind == "tv":
            season = 1
            fields.update(title_cn="不为人知的故事", title_en="The Story Untold", year=2026, tmdbid=292044,
                          season="S01", episode="E03", season_episode="S01E03")
        else:
            fields.update(production_country="US", dynamic_range="HDR10")
        title = fields['title_en' if self.folder_lang_combo.currentText() == "EN" else 'title_cn']
        file_edit, folder_edit, *_ = self.naming_editors[kind]
        folder = renamer.media_folder(Path('sample.mkv'), title, fields['year'], fields['tmdbid'], fields=fields,
                                     title_cn=fields['title_cn'], title_en=fields['title_en'], season=season,
                                     template=folder_edit.text().strip(), season_template=self.season_template_edit.text().strip())
        return folder / renamer.render_filename(file_edit.text().strip(), fields, SAMPLE['{ext}'])

    def _update_naming_previews(self):
        for kind, label in self.naming_previews.items():
            try:
                text = str(self._naming_example(kind))
            except ValueError as exc:
                text = f"模板无效：{exc}"
            label.setText(text)

    def _on_save(self):
        cfg = self.win.config
        try:
            for kind in self.naming_editors:
                self._naming_example(kind)
            raw_hours = self.cache_hours.text().strip() or "72"
            if not raw_hours.isascii() or not raw_hours.isdecimal() or len(raw_hours) > 9 or int(raw_hours) < 1:
                raise ValueError("缓存有效期须为正整数小时")
            hours = int(raw_hours)
            engine = self.engine_combo.currentText()
            field = self.ffprobe_path if engine == "ffprobe" else self.mediainfo_path
            path_text = field.text().strip()
            if path_text:
                selected = Path(path_text)
                suffixes = {".exe"} if engine == "ffprobe" else {".exe", ".dll"}
                if selected.suffix.lower() not in suffixes or not selected.is_file():
                    raise ValueError(f"请选择有效的 {engine} 文件：{path_text}")
        except ValueError as exc:
            self.win.notify("error", "设置无效", str(exc), self)
            return
        previous = dict(cfg.data)
        changes = dict(tmdb_api_key=self.key_edit.text().strip(), tmdb_language=self.lang_combo.currentText(),
                       proxy_enabled=self.proxy_switch.isChecked(), proxy_host=self.proxy_host.text().strip(),
                       rules_path=self.rules_edit.text().strip(), options_path=self.options_edit.text().strip(),
                       theme=self.theme_combo.currentText(), season_template=self.season_template_edit.text().strip(),
                       analyze_engine=engine, mediainfo_path=self.mediainfo_path.text().strip(),
                       ffprobe_path=self.ffprobe_path.text().strip(), enable_tmdb_cache=self.cache_switch.isChecked(),
                       tmdb_cache_hours=hours, folder_language=self.folder_lang_combo.currentText())
        labels = {"season_template": "季目录模板", "folder_language": "文件夹片名语言",
                  "analyze_engine": "媒体分析引擎", "mediainfo_path": "MediaInfo 路径", "ffprobe_path": "ffprobe 路径"}
        for kind, (file_edit, folder_edit, *_) in self.naming_editors.items():
            name = "电视剧" if kind == "tv" else "电影"
            for suffix, editor, legacy, desc in (("file", file_edit, "template", "文件名"),
                                                 ("folder", folder_edit, "folder_template", "文件夹")):
                key = f"{kind}_{suffix}_template"
                changes[key] = editor.text().strip()
                if (cfg.get(key) or cfg.get(legacy)) != changes[key]:
                    labels[key] = name + desc + "模板"
        changed = [label for key, label in labels.items() if cfg.get(key) != changes[key]]
        cfg.data.update(changes)
        if not cfg.save():
            cfg.data = previous
            self.win.log("保存设置失败：无法写入配置文件", "ERROR")
            self.win.notify("error", "保存失败", "无法写入配置文件", self)
            return
        if changed:
            self.win.log("设置已更新：" + "、".join(changed))
        self.win._apply_theme()
        self.win.notify("success", "已保存", "设置已保存", self)



class HistoryInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        self.win = main_window
        self.batches = []
        self._init_ui()
        self.refresh()

    STATUS_COLORS = {"已改名": ("#007064", "#83dfcb"), "已撤销": ("#526779", "#a7b9ca"),
                     "部分撤销": ("#9c5b10", "#ffce8b")}

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)
        layout.addWidget(page_heading(self, "历史记录", "按片名或批次状态查找改名记录"))
        toolbar = QHBoxLayout()
        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText("搜索片名")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMaximumWidth(320)
        toolbar.addWidget(self.search_edit, 1)
        self.status_filter = ComboBox(self)
        self.status_filter.addItems(["全部状态", *self.STATUS_COLORS])
        toolbar.addWidget(self.status_filter)
        self.summary = styled_label(self, "", size=12, light="#526779", dark="#a7b9ca")
        self.summary.setTextFormat(Qt.PlainText)
        toolbar.addWidget(self.summary)
        toolbar.addStretch(1)
        refresh_btn = PushButton(FluentIcon.SYNC, "刷新", self)
        refresh_btn.clicked.connect(self.refresh)
        toolbar.addWidget(refresh_btn)
        more = PushButton("⋯", self)
        more.setFixedWidth(40)
        more.setAccessibleName("更多历史记录操作")
        more.setToolTip("更多操作")
        self.history_menu = QMenu(more)
        self.hide_action = self.history_menu.addAction("隐藏历史记录")
        self.hide_action.triggered.connect(self._clear_history)
        more.clicked.connect(lambda: self.history_menu.popup(more.mapToGlobal(more.rect().bottomLeft())))
        toolbar.addWidget(more)
        layout.addLayout(toolbar)

        self.table = BatchTable(self)
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["操作时间", "影视名称", "类型", "文件数", "批次状态"])
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(40)
        themed_style(self.table,
                     "QTableView { background: #ffffff; border: 0; outline: 0; selection-background-color: transparent; }"
                     " QTableView::item { border-bottom: 1px solid #e8edf2; padding-left: 10px; }",
                     "QTableView { background: #1a2532; border: 0; outline: 0; selection-background-color: transparent; }"
                     " QTableView::item { border-bottom: 1px solid #2d3d4d; padding-left: 10px; }")
        header = self.table.horizontalHeader()
        header.setFixedHeight(34)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        themed_style(header,
                     "QHeaderView::section { background: #eef3f7; color: #41586a; border: 0; font-weight: 600; padding-left: 10px; }",
                     "QHeaderView::section { background: #253445; color: #bfcedc; border: 0; font-weight: 600; padding-left: 10px; }")
        for col, width in ((0, 108), (2, 82), (3, 70), (4, 118)):
            header.setSectionResizeMode(col, QHeaderView.Fixed)
            header.resizeSection(col, width)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.cellDoubleClicked.connect(self._show_details)
        self.history_stack = QStackedLayout()
        self.empty = styled_label(self, "暂无改名记录", size=17, weight=600, light="#526779", dark="#a7b9ca")
        self.empty.setAlignment(Qt.AlignCenter)
        self.history_stack.addWidget(self.empty)
        self.history_stack.addWidget(self.table)
        layout.addLayout(self.history_stack, 1)
        layout.addWidget(styled_label(self, "双击记录查看批次详情", size=11, light="#526779", dark="#a7b9ca"))
        self.search_edit.textChanged.connect(self._render_rows)
        self.status_filter.currentIndexChanged.connect(self._render_rows)
        qconfig.themeChangedFinished.connect(self._recolor_status)

    @staticmethod
    def _describe(batch):
        entries = batch['entries']
        videos = [entry for entry in entries if entry.get('kind') != '字幕'
                  and Path(entry['new']).suffix.lower() not in renamer.SUB_EXTS]
        names, kinds = {}, set()
        for entry in videos or entries:
            new, old = Path(entry['new']), Path(entry['old'])
            title = entry.get('title') or renamer.parse_one(new.name, [], {}).get('title') or new.stem
            names[title] = None
            kinds.add(entry.get('media_type') or renamer.classify_media({}, new, old))
        title = next(iter(names), '未命名')
        if len(names) > 1:
            title = f"{title} 等 {len(names)} 部"
        kind = {"movie": "电影", "tv": "电视剧"}.get(next(iter(kinds), ''), "未识别")
        return title, "混合" if len(kinds) > 1 else kind

    @staticmethod
    def _batch_status(batch):
        entries = batch["entries"]
        undone = sum(bool(e.get("undone")) for e in entries)
        if undone == len(entries):
            return "已撤销"
        return "部分撤销" if undone or batch.get("undo_closed") else "已改名"

    def refresh(self):
        try:
            batches = renamer.read_history(self.win.config.get("log_path"))
        except (OSError, ValueError) as exc:
            self.batches = []
            self.history_entries = []
            self.load_error = f"无法读取历史记录：{exc}"
        else:
            self.load_error = ""
            self.batches = [b for b in reversed(batches) if b["entries"] and not b.get("history_hidden")]
            self.history_entries = [(batch, *self._describe(batch), self._batch_status(batch)) for batch in self.batches]
        self.hide_action.setEnabled(bool(self.batches))
        self._render_rows()

    def _render_rows(self):
        query = self.search_edit.text().strip().casefold()
        selected = self.status_filter.currentText()
        visible = [(batch, title, kind, status) for batch, title, kind, status in self.history_entries
                   if query in title.casefold() and (selected == "全部状态" or status == selected)]
        self.table.clearSpans()
        self.table.setRowCount(0)
        self.row_batches = {}
        self.history_stack.setCurrentIndex(int(bool(visible)))
        self.empty.setText("无法读取历史记录" if self.load_error else
                           "没有符合条件的记录" if self.batches else "暂无改名记录")
        self.summary.setText(self.load_error or
                             (f"共 {len(visible)} 个批次" if len(visible) == len(self.batches)
                              else f"显示 {len(visible)} / {len(self.batches)} 个批次"))
        today = date.today()
        previous = object()
        for batch, title, kind, status in visible:
            stamp = str(batch.get("created") or "")[:19].replace("T", " ")
            try:
                moment = datetime.fromisoformat(stamp)
            except ValueError:
                moment = None
            day = moment.date() if moment else None
            if day != previous:
                row = self.table.rowCount()
                self.table.insertRow(row)
                self.table.setRowHeight(row, 33)
                self.table.setSpan(row, 0, 1, 5)
                if day is None:
                    label = "日期未知"
                elif day in (today, today - timedelta(days=1)):
                    label = ("今天" if day == today else "昨天") + f" · {day.month}月{day.day}日"
                else:
                    label = day.isoformat()
                item = QTableWidgetItem(label)
                item.setFlags(Qt.ItemIsEnabled)
                font = item.font()
                font.setBold(True)
                item.setFont(font)
                self.table.setItem(row, 0, item)
                previous = day
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.row_batches[row] = batch
            for col, value in enumerate((moment.strftime("%H:%M") if moment else stamp or "—",
                                         title, kind, str(len(batch["entries"])), status)):
                cell = QTableWidgetItem(value)
                cell.setToolTip(stamp if col == 0 else value)
                if col == 1:
                    font = cell.font()
                    font.setBold(True)
                    cell.setFont(font)
                self.table.setItem(row, col, cell)
        self._recolor_status()

    def _recolor_status(self):
        dark = int(isDarkTheme())
        dots = {}
        for label, colors in self.STATUS_COLORS.items():
            pixmap = QPixmap(12, 12)
            pixmap.fill(Qt.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(colors[dark]))
            painter.drawEllipse(3, 3, 6, 6)
            painter.end()
            dots[label] = QIcon(pixmap)
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, 4)
            if cell is None:
                heading = self.table.item(row, 0)
                heading.setForeground(QColor("#81ddd0" if dark else "#00756b"))
            else:
                cell.setIcon(dots[cell.text()])

    def _show_details(self, row, _column=0):
        batch = self.row_batches.get(row)
        if batch is None:
            return
        title, kind = self._describe(batch)
        parent = self.window()
        dialog = OwnerModal(parent)
        dialog.widget.setFixedWidth(min(640, max(250, parent.width() - 40)))
        heading = StrongBodyLabel(title, dialog.widget)
        heading.setWordWrap(True)
        dialog.viewLayout.addWidget(heading)
        dialog.viewLayout.addWidget(CaptionLabel(f"时间：{batch.get('created', '')}    类型：{kind}", dialog.widget))
        dialog.viewLayout.addWidget(CaptionLabel(f"重命名文件 · 共 {len(batch['entries'])} 个", dialog.widget))
        field = PlainTextEdit(dialog.widget)
        field.setObjectName("historyDetail")
        field.setReadOnly(True)
        field.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        field.setFixedHeight(max(70, min(250, 44 + 100 * len(batch['entries']), parent.height() - 230)))
        setCustomStyleSheet(field,
                            "QPlainTextEdit#historyDetail { background: #f0f5fa; color: #172332; }",
                            "QPlainTextEdit#historyDetail { background: #202631; color: #edf1f7; }")
        lines = []
        for entry in batch['entries']:
            status = ('已撤销' if entry.get('undone') else
                      '未还原 · 批次已关闭' if batch.get('undo_closed') else '已改名')
            lines.append(f"原文件名：{Path(entry['old']).name}\n新文件名：{Path(entry['new']).name}\n状态：{status}")
        field.setPlainText("\n\n".join(lines))
        dialog.viewLayout.addWidget(field)
        dialog.yesButton.setText("关闭")
        dialog.hideCancelButton()
        dialog.exec()

    def _clear_history(self):
        if not self.batches:
            return
        if QMessageBox.question(self, "隐藏历史记录", "隐藏全部历史批次（不限于当前筛选）？不会删除文件，也不会影响撤销。",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        path = self.win.config.get("log_path")
        try:
            batches = renamer.read_history(path)
            for batch in batches:
                batch['history_hidden'] = True
            renamer._save_history(path, batches)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "清空失败", str(exc))
        self.refresh()


class LogTrajectoryDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return index.data(Qt.SizeHintRole) or QSize(0, 39)

    def paint(self, painter, option, index):
        record = index.data(Qt.UserRole)
        if not record:
            return  # Expanded rows are rendered by the read-only editor widget.
        stamp, severity, title, detail, _ = record
        dark = isDarkTheme()
        rect = option.rect
        x, y, width, height = rect.x(), rect.y(), rect.width(), rect.height()
        foreground = QColor("#edf4fa" if dark else "#203343")
        muted = QColor("#abc0d0" if dark else "#526779")
        accent = QColor(({"ERROR": "#ffa5ae", "WARNING": "#ffd097"} if dark else
                         {"ERROR": "#a43345", "WARNING": "#855311"}).get(severity, "#72cdbf" if dark else "#008579"))
        painter.save()
        painter.setClipRect(rect)
        if option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver):
            painter.fillRect(rect.adjusted(12, 0, 0, 0), QColor("#233747" if dark else "#eef6f5"))
        painter.setPen(QColor("#2d494e" if dark else "#d3e9e6"))
        painter.drawLine(x + 9, y, x + 9, y + height)
        painter.setPen(QColor("#2d3d4d" if dark else "#edf1f5"))
        painter.drawLine(x + 22, rect.bottom(), rect.right(), rect.bottom())
        painter.fillRect(x + 6, y + (height - 7) // 2, 7, 7, accent)

        def draw(left, available, text, color):
            if available <= 0:
                return
            painter.setPen(color)
            text = painter.fontMetrics().elidedText(text, Qt.ElideRight, available)
            painter.drawText(x + left, y, available, height, Qt.AlignLeft | Qt.AlignVCenter, text)

        draw(23, 75, stamp[11:] if stamp else "—", muted)
        draw(109, 119 if detail else width - 217, title, accent if severity in ("ERROR", "WARNING") else foreground)
        if detail:
            draw(236, width - 340, detail, muted)
        following = index.siblingAtRow(index.row() + 1)
        expanded = following.isValid() and following.data(Qt.UserRole) is None
        draw(width - 92, 88, "收起原文 ▴" if expanded else "展开原文 ▾", muted)
        painter.restore()


class LogInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        self.win = main_window
        self._visible = []
        self._raw_text = ""
        self._detail = None
        self._init_ui()
        self.refresh()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 16)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.setSpacing(8)
        heading = QVBoxLayout()
        heading.setSpacing(3)
        heading.addWidget(styled_label(self, "运行日志", size=22, weight=700))
        heading.addWidget(styled_label(self, "按时间查看预览、归档和撤销记录", size=12,
                                       light="#526779", dark="#a7b9ca"))
        header.addLayout(heading)
        header.addStretch(1)
        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText("搜索日志")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMaximumWidth(280)
        self.search_edit.setAccessibleName("搜索日志")
        header.addWidget(self.search_edit, 1)
        header.addWidget(styled_label(self, "筛选", size=12, light="#526779", dark="#a7b9ca"))
        self.level_combo = ComboBox(self)
        self.level_combo.addItems(["全部", "INFO", "WARNING", "ERROR"])
        self.level_combo.setMinimumWidth(106)
        self.level_combo.setAccessibleName("日志级别")
        header.addWidget(self.level_combo)
        layout.addLayout(header)

        panel = QWidget(self)
        panel_style(panel, "logTrajectory", "background: #fff; border: 1px solid #dce5ed; border-radius: 10px;",
                    "background: #1a2532; border: 1px solid #2d3d4d; border-radius: 10px;")
        body = QVBoxLayout(panel)
        body.setContentsMargins(10, 4, 10, 8)
        body.setSpacing(0)
        tabs = QHBoxLayout()
        self.level_tabs = {}
        for name, index in (("全部", 0), ("警告", 2), ("错误", 3)):
            button = PushButton(name, panel)
            button.setCheckable(True)
            button.clicked.connect(lambda _, i=index: self._choose_level(i))
            self.level_tabs[name] = (index, button)
            tabs.addWidget(button)
        tabs.addStretch()
        tabs.addWidget(styled_label(panel, "时间顺序 · 最新在底部", size=12,
                                    light="#526779", dark="#a7b9ca"))
        body.addLayout(tabs)
        self.events = QListWidget(panel)
        self.events.setWordWrap(False)
        self.events.setAccessibleName("运行轨迹；点击记录展开原文")
        self.events.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.events.setItemDelegate(LogTrajectoryDelegate(self.events))
        themed_style(self.events, "QListWidget { background: #fff; border: 0; outline: 0; }",
                     "QListWidget { background: #1a2532; border: 0; outline: 0; }")
        self.events.itemClicked.connect(self._toggle_detail)
        self.events.installEventFilter(self)
        self.empty = styled_label(panel, "暂无运行日志", size=14, light="#526779", dark="#a7b9ca")
        self.empty.setTextFormat(Qt.PlainText)
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.stack = QStackedLayout()
        self.stack.addWidget(self.events)
        self.stack.addWidget(self.empty)
        body.addLayout(self.stack, 1)
        self.level_combo.currentIndexChanged.connect(self._render)
        self.search_edit.textChanged.connect(self._render)
        qconfig.themeChangedFinished.connect(self.events.viewport().update)
        qconfig.themeChangedFinished.connect(self._refresh_detail_theme)
        self.records = []
        self.load_error = ""
        layout.addWidget(panel, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.summary = styled_label(self, "", size=12, light="#526779", dark="#a7b9ca")
        self.summary.setTextFormat(Qt.PlainText)
        footer.addWidget(self.summary)
        footer.addStretch(1)
        refresh = PushButton(FluentIcon.SYNC, "刷新", self)
        refresh.clicked.connect(self.refresh)
        footer.addWidget(refresh)
        clear = PushButton(FluentIcon.DELETE, "清空日志", self)
        clear.clicked.connect(self._on_clear)
        footer.addWidget(clear)
        self.export_btn = PrimaryPushButton(FluentIcon.SAVE, "导出日志", self)
        self.export_btn.setToolTip("导出当前显示的日志，保留完整纯文本")
        self.export_btn.clicked.connect(self._on_export)
        footer.addWidget(self.export_btn)
        self.copy_btn = PushButton(FluentIcon.COPY, "复制全部", self)
        self.copy_btn.setToolTip("复制当前显示的全部日志")
        self.copy_btn.clicked.connect(self._copy_visible)
        footer.addWidget(self.copy_btn)
        layout.addLayout(footer)

    def _copy_visible(self):
        if content := self._raw_text:
            QApplication.clipboard().setText(content)
            InfoBar.success(title="已复制", content="当前显示的全部日志", parent=self,
                            duration=1200, position=InfoBarPosition.TOP_RIGHT)

    def _choose_level(self, index):
        self.level_combo.setCurrentIndex(index)
        self._sync_tabs()

    def _sync_tabs(self):
        counts = {"全部": len(self.records), "警告": 0, "错误": 0}
        for _, level, _ in self.records:
            if level == "WARNING":
                counts["警告"] += 1
            elif level == "ERROR":
                counts["错误"] += 1
        for label, (index, button) in self.level_tabs.items():
            button.setChecked(index == self.level_combo.currentIndex())
            button.setText(f"{label}  {counts[label]:,}")

    def refresh(self):
        path = Path(self.win.config.get("app_log_path"))
        self.load_error = ""
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            content = ""
        except OSError as exc:
            content = ""
            self.load_error = f"无法读取日志：{renamer.redact_log(exc)}"
        content = renamer.redact_log(content)
        self.records = []
        for raw in self.PREFIX.split(content):
            if not raw.strip():
                continue
            match = self.HEADER.match(raw)
            self.records.append((match[1] if match else "", match[2] if match else "", raw.rstrip("\n")))
        self._render()

    PREFIX = re.compile(r"(?m)(?=^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] \[(?:INFO|WARNING|ERROR)\])")
    HEADER = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] \[(INFO|WARNING|ERROR)\]\s*")

    def _render(self):
        bar = self.events.verticalScrollBar()
        previous, at_end = bar.value(), bar.value() == bar.maximum()
        self._detail = None
        self.events.clear()
        level = self.level_combo.currentText()
        query = self.search_edit.text().strip().casefold()
        self._visible = [rec for rec in self.records if (level == "全部" or level == rec[1]) and query in rec[2].casefold()]
        self._raw_text = "\n".join(rec[2] for rec in self._visible)
        self.events.setUpdatesEnabled(False)
        try:
            for stamp, severity, raw in self._visible:
                message = self.HEADER.sub("", raw, count=1).split("\n", 1)[0]
                message = re.sub(r"^\[[^\]]+\]\s+", "", message) or "原始日志"
                title, sep, detail = message.partition("：")
                if not sep or len(title) > 16:
                    title, detail = message, ""
                item = QListWidgetItem(f"{stamp} {severity} {message}")
                item.setData(Qt.UserRole, (stamp, severity, title, detail, raw))
                item.setToolTip(stamp)
                self.events.addItem(item)
        finally:
            self.events.setUpdatesEnabled(True)
        visible, total = len(self._visible), len(self.records)
        count_text = f"共 {total:,} 条日志" if visible == total else f"显示 {visible:,} / {total:,} 条"
        errors = sum(rec[1] == "ERROR" for rec in self._visible)
        warnings = sum(rec[1] == "WARNING" for rec in self._visible)
        self.summary.setText("日志读取失败" if self.load_error else f"{count_text}，{errors:,} 个错误，{warnings:,} 个警告")
        self.empty.setText(self.load_error or ("暂无匹配的日志记录" if total else "暂无运行日志"))
        self.stack.setCurrentWidget(self.events if visible else self.empty)
        self.export_btn.setEnabled(bool(visible))
        self.copy_btn.setEnabled(bool(visible))
        self._sync_tabs()
        self.events.doItemsLayout()
        bar.setValue(bar.maximum() if at_end else min(previous, bar.maximum()))

    def eventFilter(self, obj, event):
        if obj is self.events and event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if item := self.events.currentItem():
                self._toggle_detail(item)
            return True
        return super().eventFilter(obj, event)

    def _toggle_detail(self, item):
        record = item.data(Qt.UserRole)
        if not record:
            return
        row = self.events.row(item)
        if self._detail is not None:
            old_row = self.events.row(self._detail)
            was_open = old_row == row + 1
            self.events.takeItem(old_row)
            self._detail = None
            if was_open:
                return
            row = self.events.row(item)
        raw = record[-1]
        content = self._detail_text(record)
        detail = QListWidgetItem()
        detail.setFlags(Qt.ItemIsEnabled)
        detail.setSizeHint(QSize(0, min(320, max(96, 58 + 32 * len(content.splitlines())))))
        self.events.insertItem(row + 1, detail)
        self._detail = detail
        panel = QWidget(self.events)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(24, 4, 10, 8)
        layout.setSpacing(5)
        toolbar = QHBoxLayout()
        toolbar.addWidget(styled_label(panel, "批次详情", size=12, weight=700))
        toolbar.addStretch()
        copy = PushButton(FluentIcon.COPY, "复制原文", panel)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(raw))
        toolbar.addWidget(copy)
        layout.addLayout(toolbar)
        text = QTextBrowser(panel)
        text.setAccessibleName("批次详情")
        text.setOpenLinks(False)
        text.setOpenExternalLinks(False)
        text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        text.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        text.document().setDocumentMargin(12)
        text.setObjectName("logBatchDetail")
        themed_style(text,
                     "#logBatchDetail { background: #f5f8fb; color: #203343; border: 1px solid #dce7ec; border-radius: 6px; }",
                     "#logBatchDetail { background: #17232f; color: #edf4fa; border: 1px solid #334657; border-radius: 6px; }")
        text._batch_content = content
        text.setHtml(self._detail_html(content))
        layout.addWidget(text, 1)
        self.events.setItemWidget(detail, panel)
        self.events.scrollToItem(detail)

    def _refresh_detail_theme(self):
        panel = self.events.itemWidget(self._detail) if self._detail is not None else None
        if panel is not None:
            text = panel.findChild(QTextBrowser)
            position = text.verticalScrollBar().value()
            text.setHtml(self._detail_html(text._batch_content))
            text.verticalScrollBar().setValue(position)

    @staticmethod
    def _detail_html(content):
        dark = isDarkTheme()
        muted, accent, foreground = (("#abc0d0", "#8ddbd1", "#edf4fa") if dark else
                                      ("#526779", "#006d62", "#203343"))
        line = "#334657" if dark else "#dce7ec"
        fragments = []
        for index, value in enumerate(content.splitlines()):
            value = value.strip()
            left, arrow, right = value.partition(" → ")
            label, sep, source = left.partition("：")
            if index and arrow and sep and source:
                destination, _, result = right.rpartition("；")
                if not destination:
                    destination, result = right, ""
                status = f" · {escape(result)}" if result else ""
                fragments.append(f'<hr style="color:{line}"><p style="margin:5px 0 4px;color:{accent}">'
                                 f'<b>{escape(label)}</b>{status}</p>'
                                 f'<p style="margin:2px 0"><span style="color:{muted}">原路径　</span>{escape(source)}</p>'
                                 f'<p style="margin:2px 0 7px"><span style="color:{muted}">目标　　</span>{escape(destination)}</p>')
            elif value:
                color = foreground if index == 0 else muted
                fragments.append(f'<p style="margin:3px 0;color:{color}">{escape(value)}</p>')
        return f'<div style="color:{foreground};font-size:13px">' + "".join(fragments) + "</div>"

    def _detail_text(self, record):
        stamp, _, title, _, raw = record
        if "\n" in raw:
            return raw
        if title not in ("预览完成", "重命名结束", "撤销结束"):
            return raw
        match = re.match(r"^\[[^\]]+\] \[\w+\] \[([^\]]+)\] ", raw)
        if not match:
            return raw + "\n\n此旧日志未保存逐项明细。"
        try:
            batches = renamer.read_history(self.win.config.get("log_path"))
        except (OSError, ValueError):
            return raw + "\n\n无法读取关联的历史记录。"
        batch = next((b for b in batches if b.get("id") == match[1]), None)
        if batch is None:
            return raw + "\n\n未找到关联批次明细。"
        undo = title == "撤销结束"
        if undo and batch.get("undo_closed") != stamp:
            return raw + "\n\n此旧日志无法与本次撤销明细准确对应。"
        rows = []
        for entry in batch["entries"]:
            if undo and entry.get("undone") != stamp:
                continue
            source, target = (entry["new"], entry["old"]) if undo else (entry["old"], entry["new"])
            rows.append(f"{entry.get('kind') or '文件'}：{source} → {target}")
        return raw + ("\n\n历史记录中的文件明细：\n" + "\n".join(renamer.redact_log(row) for row in rows)
                      if rows else "\n\n关联历史没有记录本次的文件明细。")

    def _on_clear(self):
        path = Path(self.win.config.get("app_log_path"))
        if not path.exists():
            return
        if QMessageBox.question(self, "清空日志", "清空应用日志？不会影响改名历史。",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            path.write_text("", encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "清空失败", str(exc))
        self.refresh()

    def _on_export(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出日志",
                                              str(Path.home() / "Documents" / "Renamer" / "app.log"),
                                              "文本文件 (*.log *.txt)")
        if path:
            Path(path).write_text(self._raw_text, encoding="utf-8")


class AboutBanner(WorkbenchBanner):
    def __init__(self, parent):
        QWidget.__init__(self, parent)
        self.setFixedHeight(186)
        row = QHBoxLayout(self)
        row.setContentsMargins(28, 18, 28, 18)
        row.setSpacing(20)
        tile = QLabel(self)
        tile.setFixedSize(70, 70)
        tile.setAlignment(Qt.AlignCenter)
        tile.setPixmap(QIcon(str(Path(__file__).with_name("renamer.ico"))).pixmap(46, 46))
        surface = "background: #162d41; border: 1px solid #3c6170; border-radius: 16px;"
        panel_style(tile, "aboutAppIcon", surface, surface)
        row.addWidget(tile, 0, Qt.AlignVCenter)
        names = QVBoxLayout()
        names.setSpacing(4)
        names.addStretch()
        for value, size, color, weight in (("P I A N J I A N", 11, "#80dfd2", 700),
                                            (APP_NAME, 38, "#f5fbff", 700),
                                            ("影视重命名助手", 17, "#deebf3", 600),
                                            ("批量改名、字幕联动与归档", 13, "#bacfdc", 400)):
            names.addWidget(styled_label(self, value, size=size, weight=weight, light=color, dark=color))
        names.addStretch()
        row.addLayout(names, 1)


class AboutInterface(QWidget):
    PROJECT_URL = "https://github.com/Hy360032/video-renamer"
    RULES_URL = "https://github.com/Hy360032/my-symedia-rule"

    @staticmethod
    def _card(parent, name, title):
        card = QWidget(parent)
        panel_style(card, name, "background: #fff; border: 1px solid #dce5ed; border-radius: 11px;",
                    "background: #1a2532; border: 1px solid #2d3d4d; border-radius: 11px;")
        body = QVBoxLayout(card)
        body.setContentsMargins(18, 14, 18, 14)
        body.setSpacing(8)
        body.addWidget(styled_label(card, title, size=17, weight=700))
        return card, body

    def __init__(self, main_window: MainWindow):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 22, 24, 16)
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(ScrollArea.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: 0; }")
        page = QWidget(scroll)
        page.setObjectName("aboutSurface")
        page.setStyleSheet("#aboutSurface { background: transparent; }")
        scroll.setWidget(page)
        outer.addWidget(scroll)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 6)
        layout.setSpacing(14)
        layout.addWidget(AboutBanner(page))

        middle = QHBoxLayout()
        middle.setSpacing(14)
        workflow, body = self._card(page, "aboutWorkflow", "使用流程")
        steps = QHBoxLayout()
        steps.setSpacing(8)
        for index, (icon, title, detail) in enumerate((
            (FluentIcon.FOLDER, "导入素材", "选择视频或文件夹"),
            (FluentIcon.VIEW, "核对预览", "确认片名和新路径"),
            (FluentIcon.ACCEPT, "改名归档", "同名字幕随视频处理"),
        )):
            step = QVBoxLayout()
            step.setSpacing(7)
            tile = QWidget(workflow)
            tile.setFixedSize(36, 36)
            panel_style(tile, "aboutStepTile", "background: #e5f4f2; border-radius: 8px;",
                        "background: #233f48; border-radius: 8px;")
            tile_layout = QHBoxLayout(tile)
            tile_layout.setContentsMargins(0, 0, 0, 0)
            glyph = IconWidget(icon, tile)
            glyph.setFixedSize(17, 17)
            tile_layout.addWidget(glyph, 0, Qt.AlignCenter)
            step.addWidget(tile)
            step.addWidget(styled_label(workflow, title, size=14, weight=600))
            caption = styled_label(workflow, detail, size=12, light="#526779", dark="#a7b9ca")
            caption.setWordWrap(True)
            step.addWidget(caption)
            step.addStretch()
            steps.addLayout(step, 1)
            if index < 2:
                arrow = IconWidget(FluentIcon.RIGHT_ARROW, workflow)
                arrow.setFixedSize(15, 36)
                steps.addWidget(arrow, 0, Qt.AlignTop)
        body.addStretch()
        body.addLayout(steps)
        body.addStretch()
        note = styled_label(workflow, "改名后可在历史记录查看批次，需要时可在工作台撤销。",
                            size=12, light="#526779", dark="#a7b9ca")
        note.setWordWrap(True)
        body.addWidget(note)
        middle.addWidget(workflow, 5)

        resources, body = self._card(page, "aboutResources", "项目资源")
        body.setSpacing(4)
        for icon, label, url in ((FluentIcon.GITHUB, "GitHub 项目", self.PROJECT_URL),
                                 (FluentIcon.DOWNLOAD, "下载与更新", self.PROJECT_URL + "/releases/latest"),
                                 (FluentIcon.HISTORY, "更新记录", self.PROJECT_URL + "/blob/main/CHANGELOG.md"),
                                 (FluentIcon.FILTER, "可选识别规则", self.RULES_URL)):
            row = QHBoxLayout()
            glyph = IconWidget(icon, resources)
            glyph.setFixedSize(16, 16)
            row.addWidget(glyph)
            link = HyperlinkLabel(QUrl(url), label, resources)
            link.setMinimumHeight(36)
            row.addWidget(link, 0, Qt.AlignLeft)
            row.addStretch()
            chevron = IconWidget(FluentIcon.CHEVRON_RIGHT, resources)
            chevron.setFixedSize(12, 12)
            row.addWidget(chevron)
            body.addLayout(row)
        middle.addWidget(resources, 3)
        layout.addLayout(middle)

        tech, body = self._card(page, "aboutComponents", "技术组件")
        components = QHBoxLayout()
        for label, detail in (("GuessIt", "文件名识别"), ("TMDB", "影视匹配"),
                              ("ffprobe / MediaInfo", "媒体分析")):
            column = QVBoxLayout()
            column.setSpacing(3)
            column.addWidget(styled_label(tech, label, size=14, weight=700, light="#00756b", dark="#a2ddd6"))
            column.addWidget(styled_label(tech, detail, size=12, light="#526779", dark="#a7b9ca"))
            components.addLayout(column, 1)
        body.addLayout(components)
        layout.addWidget(tech)
        layout.addStretch(1)


def _setup_crash_protection():
    base = Path.home() / "Documents" / "Renamer"
    base.mkdir(parents=True, exist_ok=True)
    try:
        faulthandler.enable(open(base / "fault.log", "w", encoding="utf-8"))
    except Exception:
        pass
    old_hook = sys.excepthook

    def hook(exctype, value, tb):
        try:
            with open(base / "crash.log", "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] "
                        f"{''.join(traceback.format_exception(exctype, value, tb))}\n")
        except Exception:
            pass
        old_hook(exctype, value, tb)

    sys.excepthook = hook


def main():
    _setup_crash_protection()
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Hy360032.VideoRenamer")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    icon = QIcon(str(Path(__file__).resolve().with_name("renamer.ico")))
    app.setWindowIcon(icon)
    window = MainWindow()
    window.setWindowIcon(icon)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
