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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QEvent, QObject, QRectF, QTimer, QUrl, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPalette, QPen, QSyntaxHighlighter, QTextCharFormat, QTextOption
from PySide6.QtWidgets import (
    QWidget, QAbstractButton, QVBoxLayout, QHBoxLayout, QFormLayout, QFileDialog,
    QHeaderView, QAbstractItemView, QTableWidgetItem, QProgressBar,
    QApplication, QMenu, QInputDialog, QDialog, QListWidget,
    QListWidgetItem, QDialogButtonBox, QMessageBox, QLabel, QSizePolicy, QStackedLayout,
)
from qfluentwidgets import (
    FluentWindow, FluentIcon, NavigationItemPosition, setTheme, setThemeColor, Theme,
    InfoBar, InfoBarPosition, CardWidget, StrongBodyLabel, BodyLabel, MessageBoxBase,
    CaptionLabel, LineEdit, PasswordLineEdit, ComboBox, SwitchButton,
    PushButton, PrimaryPushButton, TableWidget, ScrollArea, HyperlinkLabel, PlainTextEdit, setCustomStyleSheet, isDarkTheme, qconfig,
)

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


class TMDBManualSearchDialog(QDialog):
    def __init__(self, token, initial_query="", initial_year="", language="zh-CN", parent=None):
        super().__init__(parent)
        self.token = token
        self.language = language
        self.report_error = None
        self._lookup = None
        self._lookup_timer = QTimer(self)
        self._lookup_timer.setInterval(50)
        self._lookup_timer.timeout.connect(self._poll_lookup)
        self.finished.connect(self._discard_lookup)
        self.setWindowTitle("TMDB 搜索")
        self.resize(540, 600)
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.query_edit = LineEdit(self)
        self.query_edit.setText(initial_query)
        self.year_edit = LineEdit(self)
        self.year_edit.setText(initial_year)
        self.type_combo = ComboBox(self)
        self.type_combo.addItems(["全部", "电视剧", "电影"])
        self.search_btn = PushButton("搜索", self)
        self.search_btn.clicked.connect(self._on_search)
        row = QHBoxLayout()
        row.addWidget(self.query_edit, 1)
        row.addWidget(self.year_edit)
        row.addWidget(self.type_combo)
        row.addWidget(self.search_btn)
        form.addRow("搜索条件", row)
        layout.addLayout(form)

        self.result_list = QListWidget(self)
        self.result_list.itemDoubleClicked.connect(lambda _: self.accept())
        layout.addWidget(self.result_list, 1)

        form2 = QFormLayout()
        self.id_edit = LineEdit(self)
        self.id_edit.setPlaceholderText("或输入 TMDB ID")
        self.id_type_combo = ComboBox(self)
        self.id_type_combo.addItems(["电视剧", "电影"])
        self.id_btn = PushButton("按ID查询", self)
        self.id_btn.clicked.connect(self._on_search_by_id)
        row2 = QHBoxLayout()
        row2.addWidget(self.id_edit, 1)
        row2.addWidget(self.id_type_combo)
        row2.addWidget(self.id_btn)
        form2.addRow("TMDB ID", row2)
        layout.addLayout(form2)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._ok_btn = btns.button(QDialogButtonBox.Ok)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _selected_type(self):
        return {"电视剧": "tv", "电影": "movie"}.get(self.type_combo.currentText())

    def _populate(self, cands):
        self.result_list.clear()
        for c in cands:
            label = f"{c.get('title_cn') or c.get('title') or ''} ({c.get('year','')}) [{c.get('media_type','')}]"
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, c)
            self.result_list.addItem(it)

    def _set_lookup_busy(self, busy):
        for button in (self.search_btn, self.id_btn, self._ok_btn):
            button.setEnabled(not busy)

    def _start_lookup(self, work, apply, error_title):
        if self._lookup is not None:
            return
        future = Future()
        self._lookup = (future, apply, error_title)
        self._set_lookup_busy(True)

        def run():
            # The worker owns no Qt objects; the dialog may close before it finishes.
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
            QMessageBox.warning(self, error_title, renamer.redact_log(str(exc)))
            return
        apply(result)

    def _discard_lookup(self, *_):
        self._lookup_timer.stop()
        self._lookup = None
        self._set_lookup_busy(False)

    def accept(self):
        if self._lookup is None:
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

class WorkbenchBanner(QWidget):
    """Compact film-strip masthead drawn at native resolution, with no image dependency."""

    def __init__(self, parent, title="影视重命名工作台",
                 subtitle="批量识别电影与剧集，先核对新文件名，再改名归档。"):
        super().__init__(parent)
        self.setFixedHeight(114)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 14, 24, 14)
        layout.setSpacing(4)
        layout.addStretch()
        layout.addWidget(styled_label(self, "P I A N J I A N   /   片鉴", size=11, weight=600,
                                      light="#7ae1d7", dark="#7ae1d7"))
        layout.addWidget(styled_label(self, title, size=27, weight=700,
                                      light="#f6fbff", dark="#f6fbff"))
        layout.addWidget(styled_label(self, subtitle,
                                      light="#bacfdc", dark="#bacfdc"))
        layout.addStretch()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0, QColor("#142338"))
        gradient.setColorAt(0.62, QColor("#122e40"))
        gradient.setColorAt(1, QColor("#10434b"))
        painter.setBrush(gradient)
        painter.setPen(QColor("#31515e"))
        painter.drawRoundedRect(bounds, 13, 13)
        if self.width() < 570:
            return
        painter.translate(self.width() - 174, 52)
        painter.rotate(-12)
        painter.setBrush(QColor(115, 222, 209, 12))
        painter.setPen(QPen(QColor(128, 229, 214, 75), 1))
        painter.drawRoundedRect(QRectF(-116, -35, 264, 70), 8, 8)
        for x in range(-106, 140, 16):
            for y in (-28, 23):
                painter.drawRoundedRect(QRectF(x, y, 8, 5), 1.5, 1.5)
        for x in (-105, -22, 61):
            painter.drawRoundedRect(QRectF(x, -15, 75, 30), 3, 3)
        painter.setPen(QPen(QColor("#7ae1d7"), 2))
        painter.drawLine(0, -4, 31, -4)
        painter.drawLine(0, 4, 21, 4)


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

    def log(self, msg, level="INFO", *, refresh=True):
        path = Path(self.config.get("app_log_path"))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                f.write(f"[{stamp}] [{level}] {renamer.redact_log(msg)}\n")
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


class CellPreviewDialog(MessageBoxBase):
    def __init__(self, parent):
        self._owner_drag = None
        super().__init__(parent)
        self.setDraggable(False)

    def eventFilter(self, obj, event):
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
        layout.setContentsMargins(24, 18, 24, 16)
        layout.setSpacing(12)
        layout.addWidget(WorkbenchBanner(self))

        card = QWidget(self)
        self._import_card = card
        self._style_import_card(False)
        controls = QVBoxLayout(card)
        controls.setContentsMargins(16, 12, 16, 14)
        controls.setSpacing(7)
        controls.addWidget(styled_label(card, "01   导入素材", size=15, weight=600))
        self.folder_edit = LineEdit(card)
        self.folder_edit.setText("")
        self.folder_edit.setPlaceholderText("拖入视频或文件夹，也可以从右侧选择")
        browse_btn = PushButton(FluentIcon.FOLDER, "选择文件夹", card)
        browse_btn.clicked.connect(self._on_select_folder)
        files_btn = PushButton(FluentIcon.DOCUMENT, "选择文件", card)
        files_btn.clicked.connect(self._on_select_files)
        row1 = QHBoxLayout()
        row1.addWidget(self.folder_edit, 1)
        row1.addWidget(browse_btn)
        row1.addWidget(files_btn)
        controls.addLayout(row1)

        self.name_edit = LineEdit(card)
        self.name_edit.setPlaceholderText("影视名称")
        self.year_edit = LineEdit(card)
        self.year_edit.setPlaceholderText("年份")
        self.year_edit.setFixedWidth(90)
        self.season_spin = LineEdit(card)
        self.season_spin.setPlaceholderText("季数")
        self.season_spin.setFixedWidth(70)
        self.offset_spin = LineEdit(card)
        self.offset_spin.setPlaceholderText("集数偏移")
        self.offset_spin.setFixedWidth(90)
        self.suffix_edit = LineEdit(card)
        self.suffix_edit.setPlaceholderText("发布组")
        self.suffix_edit.setToolTip("替换原发布组，填 SQFY 或 -SQFY；留空保留原发布组")
        self.suffix_edit.setText(self.win.config.get("suffix"))
        self.suffix_edit.editingFinished.connect(self._on_suffix_saved)
        row2 = QHBoxLayout()
        row2.addWidget(self.name_edit, 3)
        row2.addWidget(self.year_edit)
        row2.addWidget(self.season_spin)
        row2.addWidget(self.offset_spin)
        row2.addWidget(self.suffix_edit, 1)
        self.search_btn = PushButton(FluentIcon.SEARCH, "搜索 TMDB", card)
        self.batch_btn = PushButton("批量搜索", card)
        self.search_btn.clicked.connect(self._on_search_tmdb)
        self.batch_btn.clicked.connect(self._on_batch_search)
        row2.addWidget(self.search_btn)
        row2.addWidget(self.batch_btn)
        controls.addWidget(styled_label(card, "识别修正", size=12, weight=600,
                                        light="#526779", dark="#a7b9ca"))
        controls.addLayout(row2)
        layout.addWidget(card)


        results = QWidget(self)
        panel_style(results, "previewPanel", "background: #fff; border: 1px solid #dce5ed; border-radius: 12px;",
                    "background: #1a2532; border: 1px solid #2d3d4d; border-radius: 12px;")
        preview = QVBoxLayout(results)
        preview.setContentsMargins(14, 12, 14, 10)
        preview.setSpacing(8)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        toolbar.addWidget(styled_label(results, "02   归档预览", size=15, weight=600))
        self.row_count = styled_label(results, "0 个文件", size=11, weight=600,
                                      light="#00756b", dark="#81ddd0")
        toolbar.addWidget(self.row_count)
        toolbar.addStretch()
        self.preview_btn = PushButton(FluentIcon.VIEW, "预览", results)
        self.preview_btn.setToolTip("重新计算新文件名，不改动文件")
        self.preview_btn.clicked.connect(self._on_preview)
        self.refresh_btn = PushButton(FluentIcon.SYNC, "刷新", results)
        self.refresh_btn.clicked.connect(self._refresh_batch)
        toolbar.addWidget(self.preview_btn)
        toolbar.addWidget(self.refresh_btn)
        preview.addLayout(toolbar)

        self.progress = QProgressBar(results)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.hide()
        preview.addWidget(self.progress)

        self.table = TableWidget(results)
        self.table.setColumnCount(7)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setHorizontalHeaderLabels(["原文件名", "集数", "来源", "视频编码", "音频", "新文件名", "改名进度"])
        header = self.table.horizontalHeader()
        header.setFixedHeight(35)
        header.setMinimumSectionSize(54)
        themed_style(header,
                            "QHeaderView::section { background: #eef3f7; color: #41586a; border: 0; font-weight: 600; }",
                            "QHeaderView::section { background: #253445; color: #bfcedc; border: 0; font-weight: 600; }")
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

        body = QStackedLayout()
        preview.addLayout(body, 1)
        body.addWidget(self.table)
        empty = QWidget(results)
        empty_layout = QVBoxLayout(empty)
        empty_layout.setSpacing(5)
        empty_layout.addStretch()
        marker = styled_label(empty, "▷", size=23, weight=600, light="#00786d", dark="#83e0d3")
        marker.setFixedSize(40, 40)
        marker.setAlignment(Qt.AlignCenter)
        panel_style(marker, "emptyMarker", "font-size: 23px; color: #00786d; background: #e5f5f2; border-radius: 11px;",
                    "font-size: 23px; color: #83e0d3; background: #223f45; border-radius: 11px;")
        empty_layout.addWidget(marker, 0, Qt.AlignHCenter)
        empty_layout.addWidget(styled_label(empty, "暂无预览文件", size=16, weight=600), 0, Qt.AlignHCenter)
        empty_layout.addWidget(styled_label(empty, "拖入视频或文件夹，或使用上方按钮选择素材。",
                                            size=12, light="#526779", dark="#a7b9ca"), 0, Qt.AlignHCenter)
        empty_layout.addStretch()
        body.addWidget(empty)

        def sync_preview():
            count = self.table.rowCount()
            self.row_count.setText(f"{count} 个文件")
            body.setCurrentWidget(self.table if count else empty)

        self.table.model().rowsInserted.connect(sync_preview)
        self.table.model().rowsRemoved.connect(sync_preview)
        sync_preview()
        preview.addWidget(styled_label(results, "双击查看完整内容  ·  右键编辑单条记录", size=11,
                                       light="#526779", dark="#a7b9ca"))
        layout.addWidget(results, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(styled_label(self, "03   执行归档", size=14, weight=600))
        self.status_label = CaptionLabel("就绪", self)
        self.status_label.setMinimumWidth(0)
        # Long filenames from the background worker must not resize the window.
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status_label.setWordWrap(True)
        self.status_label.setFixedHeight(36)
        footer.addWidget(self.status_label, 1)
        self.cancel_btn = PushButton("取消后台任务", self)
        self.cancel_btn.hide()
        self.cancel_btn.clicked.connect(lambda: self._cancel_batch(user=True))
        footer.addWidget(self.cancel_btn)
        self.undo_btn = PushButton("撤销", self)
        self.undo_btn.clicked.connect(self._on_undo)
        footer.addWidget(self.undo_btn)
        self.apply_btn = PrimaryPushButton("改名并归档", self)
        self.apply_btn.setMinimumWidth(124)
        self.apply_btn.clicked.connect(self._on_apply)
        footer.addWidget(self.apply_btn)
        layout.addLayout(footer)
        self.setAcceptDrops(True)

    def _style_import_card(self, dragging):
        panel_style(self._import_card, "importPanel",
                    "background: #e9f8f5; border: 1px dashed #008579; border-radius: 12px;" if dragging else
                    "background: #fff; border: 1px solid #dce5ed; border-radius: 12px;",
                    "background: #203c42; border: 1px dashed #61cabd; border-radius: 12px;" if dragging else
                    "background: #1a2532; border: 1px solid #2d3d4d; border-radius: 12px;")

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

        self._start_batch(lambda cancel, progress: renamer.plan_renames(*args, **opts, canceled=cancel, progress=progress),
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
        self.win.log(f"预览完成：共 {len(self.plan)} 个文件，可执行 {ok}，需处理 {len(self.plan) - ok}，"
                     f"TMDB 未确定 {unmatched}，耗时 {time.perf_counter() - started:.2f} 秒")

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
        for row, item in enumerate(plan):
            if "error" in item:
                self.table.setItem(row, 0, QTableWidgetItem(Path(item["old"]).name))
                self.table.setItem(row, 5, QTableWidgetItem(""))
                status = QTableWidgetItem("预览失败")
                status.setToolTip(renamer.redact_log(item["error"]))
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
        # History stores original and destination paths. A live selection is
        # only a fallback for locating a file that was moved after renaming.
        search_folder = folder if folder and Path(folder).is_dir() else None
        self._run_file_action("撤销", renamer.undo, self.win.config.get("log_path"), folder=search_folder)

    def _run_file_action(self, action, callback, *args, **kwargs):
        issues = LogIssues()
        batch = ""

        def collect(level, message):
            nonlocal batch
            if match := re.match(r"^(\[[^\]]+\]) (.*)$", message, re.DOTALL):
                batch, message = match.groups()
            if level == "INFO":
                if message.startswith("保存失败回退"):
                    self.win.log(message, refresh=False)
                return
            if re.match(rf"^{re.escape(action)}结束：成功 \d+，跳过 \d+，失败 \d+，耗时 ", message):
                return  # The GUI emits one summary below, including for an empty undo queue.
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
                         refresh=False)
        finally:
            self.win.history.refresh()
            self.win.log_page.refresh()

    @staticmethod
    def _path_key(value):
        return os.path.normcase(os.path.abspath(value)) if value else None

    def _on_organize(self):
        folder = self.folder_edit.text().strip()
        if not folder or not Path(folder).is_dir():
            self.win.notify("warning", "提示", "请先选择文件夹", self)
            return
        lang = self.win.config.get("folder_language") or "CN"
        count = 0
        for item in self.plan:
            if "error" in item or "parsed" not in item:
                continue
            parsed = item.get("parsed", {})
            ptype = parsed.get("type")
            old_path = Path(item["old"])
            if ptype in ("tv", "episode") and parsed.get("season") is not None:
                target_dir = Path(folder) / f"Season {int(parsed['season'])}"
            elif ptype == "movie":
                title = item.get("title_en") if lang == "EN" else item.get("title_cn")
                title = title or item.get("title_cn") or parsed.get("title") or old_path.stem
                year = parsed.get("year") or ""
                folder_name = f"{title} ({year})" if year else str(title)
                tmdbid = item.get("tmdbid")
                if tmdbid:
                    folder_name += f" {{tmdb-{tmdbid}}}"
                target_dir = Path(folder) / folder_name
            else:
                continue
            target_dir.mkdir(exist_ok=True)
            try:
                shutil.move(str(old_path), str(target_dir / old_path.name))
                count += 1
                for s in item.get("subs", []):
                    shutil.move(s["old"], str(target_dir / Path(s["old"]).name))
            except Exception as e:
                self.win.log_error(e)
        self.win.log(f"整理文件夹：移动 {count} 个文件")
        self.win.notify("success", "归档完成", f"已移动 {count} 个文件", self)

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
        if title:
            dlg._on_search()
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
            for title, error in errors:
                issues.add("ERROR", error, title)
            issues.write(self.win.log, "批量搜索 TMDB")
            failed_titles = {title for title, _ in errors}
            failed = sum(parsed.get("title") in failed_titles for _, parsed in rows)
            self.win.log(f"批量搜索 TMDB 完成：命中 {len(changed)}，未命中 {len(rows) - len(changed) - failed}，查询失败影响 {failed} 个文件")
            self.status_label.setText(f"批量搜索完成：更新 {len(changed)} 个文件，{len(errors)} 个查询失败")

        self._start_batch(work, finish, "批量搜索 TMDB")
        self.status_label.setText("正在批量搜索 TMDB…")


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
        dialog.exec()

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
        if dlg.exec():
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

        heading = page_heading(self, "设置", "命名模板、媒体分析和 TMDB 连接")
        layout.addWidget(heading)
        scroll = ScrollArea(self)
        content = QWidget()
        sections = QVBoxLayout(content)
        sections.setContentsMargins(0, 0, 12, 0)
        sections.setSpacing(12)

        def section(title):
            card = CardWidget(content)
            form = QFormLayout(card)
            form.setContentsMargins(16, 14, 16, 14)
            form.setSpacing(9)
            form.setRowWrapPolicy(QFormLayout.WrapLongRows)
            form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
            form.addRow(StrongBodyLabel(title, card))
            sections.addWidget(card)
            return form

        form = section("TMDB 与网络")

        self.key_edit = PasswordLineEdit(content)
        self.key_edit.setText(self.win.config.get("tmdb_api_key"))
        self.key_edit.setPlaceholderText("TMDB v3 API Key")
        self.lang_combo = ComboBox(content)
        self.lang_combo.addItems(["zh-CN", "zh-TW", "en-US"])
        self.lang_combo.setCurrentText(self.win.config.get("tmdb_language"))
        form.addRow("TMDB API Key", self.key_edit)
        form.addRow("TMDB语言", self.lang_combo)

        self.proxy_switch = SwitchButton(content)
        self.proxy_switch.setChecked(self.win.config.get("proxy_enabled"))
        self.proxy_host = LineEdit(content)
        self.proxy_host.setText(self.win.config.get("proxy_host"))
        form.addRow("启用代理", self.proxy_switch)
        form.addRow("代理地址 host:port", self.proxy_host)

        self.cache_switch = SwitchButton(content)
        self.cache_switch.setChecked(self.win.config.get("enable_tmdb_cache"))
        self.cache_hours = LineEdit(content)
        self.cache_hours.setText(str(self.win.config.get("tmdb_cache_hours")))
        form.addRow("启用TMDB缓存", self.cache_switch)
        form.addRow("缓存小时数", self.cache_hours)

        form = section("媒体分析")
        self.engine_combo = ComboBox(content)
        self.engine_combo.addItems(["ffprobe", "mediainfo"])
        self.engine_combo.setCurrentText(self.win.config.get("analyze_engine"))
        form.addRow("分析引擎", self.engine_combo)
        self.ffprobe_path, self.ffprobe_browse = self._add_engine_path(
            form, content, "ffprobe 路径", "ffprobe_path", "留空从系统 PATH 查找", "程序 (*.exe)")
        self.mediainfo_path, self.mediainfo_browse = self._add_engine_path(
            form, content, "MediaInfo 路径", "mediainfo_path", "留空使用默认库；可选 CLI 或 DLL", "MediaInfo (*.exe *.dll)")

        form = section("命名与整理")
        self.folder_lang_combo = ComboBox(content)
        self.folder_lang_combo.addItems(["CN", "EN"])
        self.folder_lang_combo.setCurrentText(self.win.config.get("folder_language"))
        form.addRow("文件夹默认片名语言", self.folder_lang_combo)
        self.naming_editors = {}
        self.naming_previews = {}
        self.naming_reset_buttons = {}
        for kind, label in (("movie", "电影命名"), ("tv", "电视剧命名")):
            form = section(label)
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
            reset = PushButton("恢复默认", content)
            reset.setToolTip("恢复本区内置模板；保存设置后生效")
            reset.clicked.connect(lambda _, value=kind: self._reset_naming_template(value))
            self.naming_reset_buttons[kind] = reset
            actions = QHBoxLayout()
            actions.addWidget(reset)
            actions.addStretch(1)
            form.addRow(actions)
            self.naming_previews[kind] = self._add_naming_preview(form, content, "归档路径预览")
        for file_edit, folder_edit, *_ in self.naming_editors.values():
            file_edit.textChanged.connect(self._update_naming_previews)
            folder_edit.textChanged.connect(self._update_naming_previews)
        self.season_template_edit.textChanged.connect(self._update_naming_previews)
        self.folder_lang_combo.currentTextChanged.connect(self._update_naming_previews)
        self._update_naming_previews()

        form = section("外观")
        self.theme_combo = ComboBox(content)
        self.theme_combo.addItems(["Auto", "Light", "Dark"])
        self.theme_combo.setCurrentText(self.win.config.get("theme"))
        form.addRow("主题", self.theme_combo)

        form = section("高级设置")
        self.advanced_toggle = PushButton("展开文件名识别设置", content)
        self.advanced_toggle.setCheckable(True)
        form.addRow(self.advanced_toggle)

        self.advanced_panel = QWidget(content)
        advanced = QFormLayout(self.advanced_panel)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setRowWrapPolicy(QFormLayout.WrapLongRows)
        hint = CaptionLabel("两项均可留空，直接使用基础识别。自定义规则可用于锁定 TMDB 或修正季集。", self.advanced_panel)
        hint.setWordWrap(True)
        advanced.addRow(hint)
        self.rules_edit, _ = self._add_engine_path(
            advanced, self.advanced_panel, "自定义识别规则", "rules_path", "留空不加载自定义规则", "规则 (*.txt)")
        self.options_edit, _ = self._add_engine_path(
            advanced, self.advanced_panel, "GuessIt 解析配置", "options_path", "留空使用 GuessIt 默认解析", "YAML (*.yaml *.yml)")
        form.addRow(self.advanced_panel)
        self.advanced_panel.hide()
        self.advanced_toggle.toggled.connect(self._toggle_advanced)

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
        # QFormLayout creates plain QLabels for string labels, not Fluent labels.
        self._settings_labels = []
        for form_layout in content.findChildren(QFormLayout):
            for row in range(form_layout.rowCount()):
                item = form_layout.itemAt(row, QFormLayout.LabelRole)
                if item is not None and item.widget() is not None:
                    self._settings_labels.append(item.widget())
        qconfig.themeChangedFinished.connect(self._update_settings_background)
        self._update_settings_background()
        layout.addWidget(scroll, 1)
        footer = QHBoxLayout()
        footer.addWidget(CaptionLabel("保存后重新预览，应用新的命名设置。", self), 1)
        self.save_btn = PrimaryPushButton("保存设置", self)
        self.save_btn.clicked.connect(self._on_save)
        footer.addWidget(self.save_btn)
        layout.addLayout(footer)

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
        value = CaptionLabel("", parent)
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


def archive_panel(parent, name):
    surface = QWidget(parent)
    panel_style(surface, name, "background: #fff; border: 1px solid #dce5ed; border-radius: 12px;",
                "background: #1a2532; border: 1px solid #2d3d4d; border-radius: 12px;")
    layout = QVBoxLayout(surface)
    layout.setContentsMargins(15, 12, 15, 12)
    layout.setSpacing(10)
    return surface, layout


class HistoryInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        self.win = main_window
        self.batches = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)
        layout.addWidget(page_heading(self, "历史记录", "按批次回看影视文件的改名与撤销结果"))
        panel, body = archive_panel(self, "historyPanel")
        toolbar = QHBoxLayout()
        toolbar.addWidget(styled_label(panel, "改名批次", size=15, weight=600))
        self.summary = styled_label(panel, "共 0 条记录", size=12, light="#00756b", dark="#81ddd0")
        self.summary.setTextFormat(Qt.PlainText)
        toolbar.addWidget(self.summary)
        toolbar.addStretch()
        self.clear_btn = PushButton(FluentIcon.DELETE, "清空记录", panel)
        self.clear_btn.clicked.connect(self._clear_history)
        toolbar.addWidget(self.clear_btn)
        body.addLayout(toolbar)
        self.table = TableWidget(panel)
        self.table.setColumnCount(5)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setHorizontalHeaderLabels(["操作时间", "影视名称", "类型", "文件数", "批次状态"])
        header = self.table.horizontalHeader()
        header.setFixedHeight(36)
        header.setMinimumSectionSize(78)
        themed_style(header,
                     "QHeaderView::section { background: #eef3f7; color: #41586a; border: 0; font-weight: 600; }",
                     "QHeaderView::section { background: #253445; color: #bfcedc; border: 0; font-weight: 600; }")
        for column in range(5):
            header.setSectionResizeMode(column, QHeaderView.Stretch if column == 1 else QHeaderView.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.resizeSection(0, 166)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.cellDoubleClicked.connect(self._show_details)
        self.empty = styled_label(panel, "暂无改名记录", size=16, weight=600, light="#526779", dark="#a7b9ca")
        self.empty.setAlignment(Qt.AlignCenter)
        self.history_view = QStackedLayout()
        self.history_view.addWidget(self.table)
        self.history_view.addWidget(self.empty)
        body.addLayout(self.history_view, 1)
        body.addWidget(styled_label(panel, "双击批次查看原文件名、新文件名和逐文件状态。", size=12,
                                    light="#526779", dark="#a7b9ca"))
        layout.addWidget(panel, 1)
        self.refresh()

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

    def refresh(self):
        self.batches = []
        self.table.setRowCount(0)
        self.clear_btn.setEnabled(False)
        self.history_view.setCurrentWidget(self.empty)
        try:
            batches = renamer.read_history(self.win.config.get("log_path"))
        except (OSError, ValueError) as exc:
            self.summary.setText(f"无法读取历史记录：{exc}")
            return
        self.batches = [b for b in reversed(batches) if b['entries'] and not b.get('history_hidden')]
        self.summary.setText(f"共 {len(self.batches)} 条记录")
        self.clear_btn.setEnabled(bool(self.batches))
        self.table.setRowCount(len(self.batches))
        if self.batches:
            self.history_view.setCurrentWidget(self.table)
        for row, batch in enumerate(self.batches):
            title, kind = self._describe(batch)
            count = len(batch['entries'])
            undone = sum(bool(entry.get('undone')) for entry in batch['entries'])
            status = '已撤销' if undone == count else '部分撤销' if undone or batch.get('undo_closed') else '已改名'
            timestamp = str(batch.get('created') or '')[:19].replace('T', ' ')
            for col, value in enumerate((timestamp, title, kind, str(count), status)):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                if col != 1:
                    cell.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, col, cell)

    def _show_details(self, row, _column=0):
        if not 0 <= row < len(self.batches):
            return
        batch = self.batches[row]
        title, kind = self._describe(batch)
        parent = self.window()
        dialog = MessageBoxBase(parent)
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
        if QMessageBox.question(self, "清空记录", "清空历史列表？不会删除文件，也不会影响撤销。",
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


class LogHighlight(QSyntaxHighlighter):
    PREFIX = re.compile(r"^(\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\]) (\[(INFO|WARNING|ERROR)\])")

    def __init__(self, document):
        super().__init__(document)
        qconfig.themeChangedFinished.connect(self.rehighlight)

    def highlightBlock(self, text):
        if not (match := self.PREFIX.match(text)):
            return
        dark = isDarkTheme()
        colors = {"INFO": ("#006e62", "#79e0ce"), "WARNING": ("#8a5000", "#ffc87d"),
                  "ERROR": ("#ad2a3a", "#ff9da8")}
        stamp = QTextCharFormat()
        stamp.setForeground(QColor("#9fb2c7" if dark else "#526779"))
        self.setFormat(0, match.end(1), stamp)
        tag = QTextCharFormat()
        tag.setForeground(QColor(colors[match[3]][int(dark)]))
        tag.setFontWeight(700)
        self.setFormat(match.start(2), len(match[2]), tag)


class LogInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        self.win = main_window
        self._init_ui()
        self.refresh()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)
        layout.addWidget(page_heading(self, "运行日志", "查看识别、归档与异常信息，按级别或关键词筛选"))
        panel, body = archive_panel(self, "logPanel")
        toolbar = QHBoxLayout()
        toolbar.addWidget(styled_label(panel, "日志记录", size=15, weight=600))
        self.summary = styled_label(panel, "", size=12, light="#00756b", dark="#81ddd0")
        toolbar.addWidget(self.summary)
        toolbar.addStretch()
        for icon, title, callback in ((FluentIcon.SYNC, "刷新", self.refresh),
                                      (FluentIcon.SAVE, "导出", self._on_export),
                                      (FluentIcon.DELETE, "清空", self._on_clear)):
            button = PushButton(icon, title, panel)
            button.clicked.connect(callback)
            toolbar.addWidget(button)
        body.addLayout(toolbar)

        filters = QHBoxLayout()
        filters.addWidget(styled_label(panel, "级别", size=12, weight=600))
        self.level_combo = ComboBox(panel)
        self.level_combo.addItems(["全部", "INFO", "WARNING", "ERROR"])
        self.level_combo.setMinimumWidth(122)
        filters.addWidget(self.level_combo)
        self.search_edit = LineEdit(panel)
        self.search_edit.setPlaceholderText("搜索文件名、批次或错误内容")
        self.search_edit.setClearButtonEnabled(True)
        filters.addWidget(self.search_edit, 1)
        body.addLayout(filters)
        self.text = PlainTextEdit(panel)
        self.text.setObjectName("appLogText")
        self.text.setPlaceholderText("暂无匹配的日志记录")
        self.text.setDocumentTitle("片鉴运行日志")
        self.text.document().setDocumentMargin(12)
        themed_style(self.text,
                     "QPlainTextEdit { background: #f5f8fb; color: #24394b; border: 1px solid #dce5ed; border-radius: 8px; font-size: 13px; }",
                     "QPlainTextEdit { background: #131d28; color: #dce8f3; border: 1px solid #2d3d4d; border-radius: 8px; font-size: 13px; }")
        self.text.setReadOnly(True)
        self.log_highlight = LogHighlight(self.text.document())
        self.level_combo.currentIndexChanged.connect(self.refresh)
        self.search_edit.textChanged.connect(self.refresh)
        body.addWidget(self.text, 1)
        body.addWidget(styled_label(panel, "导出仅包含当前筛选结果，保留原始文本格式。", size=12,
                                    light="#526779", dark="#a7b9ca"))
        layout.addWidget(panel, 1)

    def refresh(self):
        path = Path(self.win.config.get("app_log_path"))
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            content = ""
        except OSError as exc:
            self.text.setPlainText(f"无法读取日志：{exc}")
            return
        content = renamer.redact_log(content)
        level = self.level_combo.currentText()
        query = self.search_edit.text().strip().casefold()
        records = [record for record in re.split(
            r"(?m)(?=^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] \[(?:INFO|WARNING|ERROR)\])", content
        ) if record.strip()]
        visible = [record for record in records
                   if (level == "全部" or re.match(rf"^\[[^\n]+?\] \[{level}\]", record))
                   and query in record.casefold()]
        self.summary.setText(f"显示 {len(visible)} / {len(records)} 条")
        bar = self.text.verticalScrollBar()
        previous = bar.value()
        at_end = previous == bar.maximum()
        self.text.setPlainText("\n".join(record.rstrip("\n") for record in visible))
        bar.setValue(bar.maximum() if at_end else min(previous, bar.maximum()))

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
        path, _ = QFileDialog.getSaveFileName(self, "导出日志", str(Path.home() / "Documents" / "Renamer" / "app.log"), "文本文件 (*.log *.txt)")
        if path:
            Path(path).write_text(self.text.toPlainText(), encoding="utf-8")


class AboutInterface(QWidget):
    PROJECT_URL = "https://github.com/Hy360032/video-renamer"
    RULES_URL = "https://github.com/Hy360032/my-symedia-rule"

    def __init__(self, main_window: MainWindow):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 16)
        layout.setSpacing(12)
        layout.addWidget(WorkbenchBanner(self, "关于片鉴", "影视重命名助手 · 批量改名、字幕联动与归档"))

        overview, content = archive_panel(self, "aboutOverview")
        content.addWidget(styled_label(overview, "先预览，再归档", size=17, weight=600))
        intro = styled_label(overview, "导入电影或剧集，核对目标文件名和归档位置，再执行改名。"
                             "同名字幕随视频整理；改名后可在历史记录中查看结果，需要时撤销。",
                             light="#526779", dark="#a7b9ca")
        intro.setWordWrap(True)
        content.addWidget(intro)
        layout.addWidget(overview)

        tech, content = archive_panel(self, "aboutTechnology")
        content.addWidget(styled_label(tech, "识别与分析", size=17, weight=600))
        for name, detail in (("GuessIt", "解析文件名，补充识别中文季集号"),
                             ("TMDB", "匹配影视条目和片名；使用时需配置 TMDB v3 API Key"),
                             ("ffprobe / MediaInfo", "读取分辨率、编码、音轨等媒体信息")):
            row = QHBoxLayout()
            heading = styled_label(tech, name, weight=600)
            heading.setFixedWidth(150)
            row.addWidget(heading)
            description = styled_label(tech, detail, light="#526779", dark="#a7b9ca")
            description.setWordWrap(True)
            row.addWidget(description, 1)
            content.addLayout(row)
        layout.addWidget(tech)

        links, content = archive_panel(self, "aboutLinks")
        content.addWidget(styled_label(links, "项目资源", size=17, weight=600))
        row = QHBoxLayout()
        for url, label in ((self.PROJECT_URL, "GitHub 项目"),
                           (self.PROJECT_URL + "/releases/latest", "下载与更新"),
                           (self.RULES_URL, "可选识别规则")):
            row.addWidget(HyperlinkLabel(QUrl(url), label, links))
        row.addStretch(1)
        content.addLayout(row)
        layout.addWidget(links)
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
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {''.join(traceback.format_exception(exctype, value, tb))}\n")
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
