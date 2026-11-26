"""Renamer - 完整 Fluent 版（仿 FilmNamer UI）"""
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

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QFileDialog,
    QHeaderView, QAbstractItemView, QTableWidgetItem, QProgressBar,
    QTextEdit, QApplication, QMenu, QInputDialog, QDialog, QListWidget,
    QListWidgetItem, QDialogButtonBox, QMessageBox,
)
from qfluentwidgets import (
    FluentWindow, FluentIcon, NavigationItemPosition, setTheme, Theme,
    InfoBar, InfoBarPosition, CardWidget, StrongBodyLabel, BodyLabel,
    CaptionLabel, LineEdit, PasswordLineEdit, ComboBox, SwitchButton,
    PushButton, PrimaryPushButton, TableWidget, ScrollArea, HyperlinkLabel,
)

import renamer


APP_NAME = "Renamer"
SAMPLE = {
    "{Title_CN}": "奥本海默",
    "{Title_EN}": "Oppenheimer",
    "{Year}": "2023",
    "{Season}": "S01",
    "{Episode}": "E01",
    "{Resolution}": "2160p",
    "{Source}": "WEB-DL",
    "{Video_Codec}": "HEVC",
    "{HDR}": "HDR10",
    "{Audio_Codec}": "DTS-HD.MA.5.1",
    "{Audio}": "DTS-HD MA 5.1",
    "{Channels}": "5.1",
    "{Group}": "Wiki",
    "{ext}": ".mkv",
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
        "template": "{Title_CN}.{Year}.{Season}{Episode}.{Resolution}.{Source}.{Video_Codec}.{HDR}.{Audio_Codec}{ext}",
        "rules_path": r"D:\DeepseekHarnessSJ\my-symedia-rule\custom_words.txt",
        "options_path": r"D:\Downloads\options.yaml",
        "default_folder": "",
        "theme": "Auto",
        "suffix": "",
        "analyze_engine": "ffprobe",
        "mediainfo_path": "",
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
                self.data.update(json.loads(Path(self.PATH).read_text(encoding="utf-8")))
        except Exception:
            pass

    def save(self):
        try:
            self.PATH.parent.mkdir(parents=True, exist_ok=True)
            Path(self.PATH).write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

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
        search_btn = PushButton("搜索", self)
        search_btn.clicked.connect(self._on_search)
        row = QHBoxLayout()
        row.addWidget(self.query_edit, 1)
        row.addWidget(self.year_edit)
        row.addWidget(self.type_combo)
        row.addWidget(search_btn)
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
        id_btn = PushButton("按ID查询", self)
        id_btn.clicked.connect(self._on_search_by_id)
        row2 = QHBoxLayout()
        row2.addWidget(self.id_edit, 1)
        row2.addWidget(self.id_type_combo)
        row2.addWidget(id_btn)
        form2.addRow("TMDB ID", row2)
        layout.addLayout(form2)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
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

    def _on_search(self):
        query = self.query_edit.text().strip()
        if not query:
            return
        year = self.year_edit.text().strip()
        try:
            results = renamer.tmdb_search_multi(self.token, query, language=self.language)
        except Exception as e:
            QMessageBox.warning(self, "搜索失败", str(e))
            return
        best = renamer.pick_best(results, media_type=self._selected_type(), year=int(year) if year.isdigit() else None)
        cands = best.get("candidates", [])
        if not cands and best.get("pick"):
            cands = [best["pick"]]
        self._populate(cands)

    def _on_search_by_id(self):
        raw = self.id_edit.text().strip()
        if not raw.isdigit():
            return
        media_type = "tv" if self.id_type_combo.currentText() == "电视剧" else "movie"
        try:
            det = renamer.tmdb_get_details(self.token, int(raw), media_type, language=self.language)
        except Exception as e:
            QMessageBox.warning(self, "查询失败", str(e))
            return
        cand = {"tmdbid": det["tmdbid"], "media_type": det["media_type"], "title_cn": det["title_cn"],
                "original_title": det.get("original_title") or "", "year": det.get("year") or ""}
        self._populate([cand])
        self.result_list.setCurrentRow(0)

    def get_selected(self):
        it = self.result_list.currentItem()
        return it.data(Qt.UserRole) if it else None


class MainWindow(FluentWindow):
    def __init__(self):
        super().__init__()
        self.config = Config()
        self._apply_theme()
        self.setWindowTitle(f"{APP_NAME} - 影视重命名助手")
        self.resize(1240, 800)
        self._init_navigation()

    def _apply_theme(self):
        theme = self.config.get("theme")
        setTheme({"Dark": Theme.DARK, "Light": Theme.LIGHT}.get(theme, Theme.AUTO))

    def _init_navigation(self):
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

        self.addSubInterface(self.home, FluentIcon.HOME, "主页")
        self.addSubInterface(self.history, FluentIcon.HISTORY, "历史记录")
        self.addSubInterface(self.log_page, FluentIcon.DOCUMENT, "日志")
        self.addSubInterface(self.settings, FluentIcon.SETTING, "设置", position=NavigationItemPosition.BOTTOM)
        self.addSubInterface(self.about, FluentIcon.INFO, "关于", position=NavigationItemPosition.BOTTOM)

    def notify(self, level, title, content, parent=None):
        target = parent or self
        fn = {"success": InfoBar.success, "warning": InfoBar.warning,
              "error": InfoBar.error, "info": InfoBar.info}.get(level, InfoBar.info)
        fn(title=title, content=content, parent=target, duration=2500, position=InfoBarPosition.TOP_RIGHT)

    def log(self, msg, level="INFO"):
        path = Path(self.config.get("app_log_path"))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [{level}] {msg}\n")
        except Exception:
            pass
        if hasattr(self, "log_page"):
            self.log_page.refresh()

    def log_error(self, e):
        self.log(traceback.format_exc(), level="ERROR")


class HomeInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        self.win = main_window
        self.plan = []
        self.selected_files = []
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)

        title = StrongBodyLabel("影视文件重命名", self)
        title.setStyleSheet("font-size: 24px; font-weight: 700;")
        layout.addWidget(title)

        card = CardWidget(self)
        form = QFormLayout(card)
        form.setContentsMargins(16, 14, 16, 14)
        form.setSpacing(10)

        self.folder_edit = LineEdit(card)
        self.folder_edit.setText("")
        self.folder_edit.setPlaceholderText("选择或拖入视频文件夹...")
        browse_btn = PushButton("选择文件夹", card)
        browse_btn.clicked.connect(self._on_select_folder)
        files_btn = PushButton("选择文件", card)
        files_btn.clicked.connect(self._on_select_files)
        row1 = QHBoxLayout()
        row1.addWidget(self.folder_edit, 1)
        row1.addWidget(browse_btn)
        row1.addWidget(files_btn)
        form.addRow("视频目录", row1)

        self.name_edit = LineEdit(card)
        self.name_edit.setPlaceholderText("影视名称...")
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
        self.suffix_edit.setPlaceholderText("后缀")
        self.suffix_edit.setText(self.win.config.get("suffix"))
        self.suffix_edit.editingFinished.connect(self._on_suffix_saved)
        row2 = QHBoxLayout()
        row2.addWidget(self.name_edit, 1)
        row2.addWidget(self.year_edit)
        row2.addWidget(self.season_spin)
        row2.addWidget(self.offset_spin)
        row2.addWidget(self.suffix_edit)
        self.search_btn = PushButton("搜索TMDB", card)
        self.batch_btn = PushButton("批量搜索", card)
        self.search_btn.clicked.connect(self._on_search_tmdb)
        self.batch_btn.clicked.connect(self._on_batch_search)
        row2.addWidget(self.search_btn)
        row2.addWidget(self.batch_btn)
        form.addRow("识别设置", row2)

        self.preview_btn = PrimaryPushButton("预览", card)
        self.apply_btn = PushButton("执行重命名", card)
        self.undo_btn = PushButton("撤销", card)
        self.refresh_btn = PushButton("刷新", card)
        self.preview_btn.clicked.connect(self._on_preview)
        self.apply_btn.clicked.connect(self._on_apply)
        self.undo_btn.clicked.connect(self._on_undo)
        self.refresh_btn.clicked.connect(self._on_preview)
        row3 = QHBoxLayout()
        row3.setSpacing(8)
        for b in (self.preview_btn, self.apply_btn, self.undo_btn, self.refresh_btn):
            row3.addWidget(b)
        form.addRow("操作", row3)

        self.progress = QProgressBar(card)
        self.progress.setVisible(False)
        self.status_label = CaptionLabel("就绪", card)
        self.status_label.setStyleSheet("color: #888;")
        form.addRow("进度", self.progress)
        form.addRow("状态", self.status_label)
        layout.addWidget(card)

        self.table = TableWidget(self)
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels(["原文件名", "集数", "来源", "视频编码", "音频", "新文件名", "状态"])
        header = self.table.horizontalHeader()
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
        layout.addWidget(self.table, 1)

        self.setAcceptDrops(True)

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
            self.folder_edit.setText(path)
            self.selected_files = []
            self.win.config.set("default_folder", path)
            self._on_preview()

    def _on_select_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择视频文件", self.win.config.get("default_folder") or str(Path.home()),
                                                "视频文件 (*.mkv *.mp4 *.avi *.ts *.m2ts *.mov *.wmv *.webm *.flv);;所有文件 (*)")
        if files:
            self.selected_files = files
            self.folder_edit.setText("已选择 " + str(len(files)) + " 个文件")
            self._on_preview()

    def _build_plan(self):
        self._apply_proxy()
        renamer.CACHE_ENABLED = bool(self.win.config.get("enable_tmdb_cache"))
        renamer.CACHE_HOURS = int(self.win.config.get("tmdb_cache_hours") or 72)
        engine = self.win.config.get("analyze_engine") or "ffprobe"
        mediainfo_path = self.win.config.get("mediainfo_path") or None
        if self.selected_files:
            rules = renamer.load_rules(self.win.config.get("rules_path"))
            with open(self.win.config.get("options_path"), encoding="utf-8") as f:
                cfg = __import__("yaml").safe_load(f)
            plan = []
            token = self._token()
            for path in self.selected_files:
                p = Path(path)
                try:
                    parsed = renamer.parse_one(p.name, rules, cfg)
                    probed = renamer.probe_any(str(p), engine, mediainfo_path)
                    title_cn, tmdbid, status = p.stem, None, "no_token"
                    if token:
                        res = renamer.resolve_title_cn(token, parsed)
                        if res.get("status") == "matched":
                            title_cn = res["pick"]["title_cn"]
                            tmdbid = res["pick"]["tmdbid"]
                            status = "matched"
                        else:
                            status = res.get("status") or "not_found"
                            if res.get("status") == "error":
                                status = f"error: {res.get('error')}"
                    fields = renamer.build_fields(parsed, probed, title_cn, tmdbid, p.suffix.lower(), p.name)
                    new_name = renamer.render(renamer.FILE_TPL, fields)
                    new_video = p.with_name(new_name)
                    subs = []
                    for s in renamer.find_subtitles(p):
                        suffix = s.name[len(p.stem):]
                        subs.append({"old": str(s), "new": str(new_video.with_name(Path(new_name).stem + suffix))})
                    plan.append({"old": str(p), "new": str(new_video), "subs": subs, "status": status,
                                 "title_cn": title_cn, "tmdbid": tmdbid, "parsed": parsed, "probed": probed})
                except Exception as e:
                    plan.append({"old": str(p), "error": str(e)})
            return plan
        folder = self.folder_edit.text().strip()
        if not folder or not Path(folder).is_dir():
            return []
        return renamer.plan_renames(folder, self.win.config.get("rules_path"),
                                    self.win.config.get("options_path"), token=self._token(),
                                    engine=engine, mediainfo_path=mediainfo_path)

    def _on_preview(self):
        self.win.config.set("suffix", self.suffix_edit.text().strip())
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.status_label.setText("正在扫描并解析...")
        self.win.log("开始预览")
        try:
            self.plan = self._build_plan()
        except Exception as e:
            self.win.log_error(e)
            self.progress.setVisible(False)
            self.win.notify("error", "预览失败", str(e), self)
            self.status_label.setText("预览失败")
            return
        for item in self.plan:
            if "parsed" in item:
                parsed = dict(item["parsed"])
                parsed.setdefault("_orig_episode", parsed.get("episode"))
                item["parsed"] = parsed
        self.progress.setVisible(False)
        self._apply_overrides()
        self._apply_source_inference()
        self._apply_blu_ray_inference()
        self._fill_table(self.plan)
        self._smart_prefill()
        ok = sum(1 for p in self.plan if "error" not in p)
        self.status_label.setText(f"预览完成：{ok}/{len(self.plan)} 个可重命名")
        self.win.notify("success", "预览完成", f"{ok}/{len(self.plan)} 个文件", self)
        self.win.log(f"预览完成 {ok}/{len(self.plan)}")

    def _apply_overrides(self):
        name = self.name_edit.text().strip()
        year = self.year_edit.text().strip()
        season = self.season_spin.text().strip()
        offset = self.offset_spin.text().strip()
        suffix = self.suffix_edit.text().strip()
        if not (name or year or season or offset or suffix):
            return
        for item in self.plan:
            if "error" in item or "parsed" not in item:
                continue
            parsed = dict(item["parsed"])
            if name:
                item["title_cn"] = name
            if year.isdigit():
                parsed["year"] = int(year)
            if season.lstrip("-").isdigit():
                parsed["season"] = int(season)
            if offset.lstrip("-").isdigit():
                if parsed.get("episode") is not None:
                    parsed["episode"] = int(parsed["episode"]) + int(offset)
            title = item.get("title_cn") or ""
            if suffix and not title.endswith(suffix):
                title += suffix
            fields = renamer.build_fields(parsed, item.get("probed", {}), title, item.get("tmdbid"),
                                          Path(item["old"]).suffix.lower(), item["parsed"].get("original_name", Path(item["old"]).name))
            new_name = renamer.render(renamer.FILE_TPL, fields)
            new_video = Path(item["old"]).with_name(new_name)
            item["new"] = str(new_video)
            for s in item.get("subs", []):
                s["new"] = str(new_video.with_name(Path(new_name).stem + Path(s["old"]).name[len(Path(item["old"]).stem):]))

    def _fill_table(self, plan):
        self.table.setRowCount(0)
        self.table.setRowCount(len(plan))
        for row, item in enumerate(plan):
            if "error" in item:
                self.table.setItem(row, 0, QTableWidgetItem(Path(item["old"]).name))
                self.table.setItem(row, 5, QTableWidgetItem(""))
                self.table.setItem(row, 6, QTableWidgetItem("错误"))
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
            self.table.setItem(row, 5, QTableWidgetItem(Path(item["new"]).name))
            self.table.setItem(row, 6, QTableWidgetItem(str(item.get("status", ""))))

    def _on_apply(self):
        if not self.plan:
            self.win.notify("warning", "提示", "请先预览", self)
            return
        try:
            renamer.apply_plan(self.plan, self.win.config.get("log_path"))
        except Exception as e:
            self.win.log_error(e)
            self.win.notify("error", "重命名失败", str(e), self)
            return
        self.win.log("执行重命名完成")
        self.win.notify("success", "完成", f"已重命名，日志：{self.win.config.get('log_path')}", self)
        self.win.history.refresh()

    def _on_undo(self):
        log = self.win.config.get("log_path")
        if not Path(log).exists():
            self.win.notify("warning", "提示", "没有可撤销的日志", self)
            return
        try:
            renamer.undo(log)
        except Exception as e:
            self.win.log_error(e)
            self.win.notify("error", "撤销失败", str(e), self)
            return
        self.win.log("撤销完成")
        self.win.notify("success", "完成", "已撤销", self)
        self.win.history.refresh()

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

    def _smart_prefill(self):
        for item in self.plan:
            if "error" in item or "parsed" not in item:
                continue
            parsed = item.get("parsed", {})
            title = item.get("title_cn") or parsed.get("title") or ""
            if title:
                self.name_edit.setText(title)
            if parsed.get("year"):
                self.year_edit.setText(str(parsed.get("year")))
            if parsed.get("season") is not None:
                self.season_spin.setText(str(parsed.get("season")))
            return

    def _selected_rows(self):
        return sorted({idx.row() for idx in self.table.selectedIndexes()})

    def _rerender_item(self, item):
        parsed = item.get("parsed", {})
        probed = item.get("probed", {})
        fields = renamer.build_fields(parsed, probed, item.get("title_cn"), item.get("tmdbid"),
                                      Path(item["old"]).suffix.lower(), parsed.get("original_name", Path(item["old"]).name))
        new_name = renamer.render(renamer.FILE_TPL, fields)
        new_video = Path(item["old"]).with_name(new_name)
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
        parsed["type"] = "movie" if pick.get("media_type") == "movie" else "tv"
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
        dlg = TMDBManualSearchDialog(token, self.name_edit.text().strip(), self.year_edit.text().strip(),
                                     self.win.config.get("tmdb_language"), self)
        if dlg.exec():
            pick = dlg.get_selected()
            if pick:
                self.name_edit.setText(pick.get("title_cn") or "")
                self.year_edit.setText(str(pick.get("year") or ""))
                for item in self.plan:
                    if "error" not in item:
                        self._apply_tmdb_pick(item, pick)
                self._fill_table(self.plan)

    def _on_batch_search(self):
        token = self._token()
        if not token:
            self.win.notify("warning", "提示", "请先在设置里填 TMDB API Key", self)
            return
        self._apply_proxy()
        changed = 0
        for item in self.plan:
            if "error" in item:
                continue
            parsed = item.get("parsed", {})
            query = parsed.get("title") or ""
            if not query:
                continue
            try:
                results = renamer.tmdb_search_multi(token, query, language=self.win.config.get("tmdb_language"))
            except Exception as e:
                self.win.notify("error", "批量搜索报错", str(e), self)
                return
            want = "movie" if parsed.get("type") == "movie" else "tv"
            best = renamer.pick_best(results, media_type=want, year=parsed.get("year"))
            if best.get("status") == "matched":
                self._apply_tmdb_pick(item, best["pick"])
                changed += 1
        self._apply_source_inference()
        self._fill_table(self.plan)
        self.win.notify("success", "批量搜索", f"更新 {changed} 个文件", self)

    def _show_context_menu(self, pos):
        rows = self._selected_rows()
        if not rows:
            return
        menu = QMenu(self)
        if len(rows) == 1:
            menu.addAction("单独搜索TMDB", lambda: self._search_single_video(rows[0]))
            menu.addAction("单独预览", lambda: self._preview_single_video(rows[0]))
        menu.addAction("批量设置季数", lambda: self._batch_set_season(rows))
        menu.addAction("批量设置集数偏移", lambda: self._batch_set_offset(rows))
        menu.addAction("目标映射 (E?→E?)", lambda: self._batch_map_offset(rows))
        menu.addAction("重置选中偏移", lambda: self._reset_offset(rows))
        menu.exec(self.table.viewport().mapToGlobal(pos))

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
            self.win.notify("error", "搜索失败", str(e), self)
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
                self._apply_tmdb_pick(item, pick)
                self._fill_table(self.plan)

    def _preview_single_video(self, row):
        if 0 <= row < len(self.plan):
            item = self.plan[row]
            if "error" not in item:
                self.win.notify("info", "已预览", f"{Path(item['old']).name} -> {Path(item['new']).name}", self)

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
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not urls:
            return
        paths = [u.toLocalFile() for u in urls]
        if Path(paths[0]).is_dir():
            self.folder_edit.setText(paths[0])
            self.selected_files = []
        else:
            self.selected_files = paths
            self.folder_edit.setText("已选择 " + str(len(paths)) + " 个文件")
        self._on_preview()


class SettingsInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        self.win = main_window
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)

        scroll = ScrollArea(self)
        content = QWidget()
        form = QFormLayout(content)
        form.setContentsMargins(16, 12, 16, 12)
        form.setSpacing(12)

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

        self.rules_edit = LineEdit(content)
        self.rules_edit.setText(self.win.config.get("rules_path"))
        self.options_edit = LineEdit(content)
        self.options_edit.setText(self.win.config.get("options_path"))
        form.addRow("规则文件", self.rules_edit)
        form.addRow("options.yaml", self.options_edit)

        self.engine_combo = ComboBox(content)
        self.engine_combo.addItems(["ffprobe", "mediainfo"])
        self.engine_combo.setCurrentText(self.win.config.get("analyze_engine"))
        self.mediainfo_path = LineEdit(content)
        self.mediainfo_path.setText(self.win.config.get("mediainfo_path"))
        form.addRow("分析引擎", self.engine_combo)
        form.addRow("MediaInfo路径", self.mediainfo_path)

        self.cache_switch = SwitchButton(content)
        self.cache_switch.setChecked(self.win.config.get("enable_tmdb_cache"))
        self.cache_hours = LineEdit(content)
        self.cache_hours.setText(str(self.win.config.get("tmdb_cache_hours")))
        form.addRow("启用TMDB缓存", self.cache_switch)
        form.addRow("缓存小时数", self.cache_hours)

        self.folder_lang_combo = ComboBox(content)
        self.folder_lang_combo.addItems(["CN", "EN"])
        self.folder_lang_combo.setCurrentText(self.win.config.get("folder_language"))
        form.addRow("文件夹语言", self.folder_lang_combo)

        self.theme_combo = ComboBox(content)
        self.theme_combo.addItems(["Auto", "Light", "Dark"])
        self.theme_combo.setCurrentText(self.win.config.get("theme"))
        form.addRow("主题", self.theme_combo)

        self.template_edit = LineEdit(content)
        self.template_edit.setText(self.win.config.get("template"))
        form.addRow("命名模板", self.template_edit)

        tags = ["{Title_CN}", "{Title_EN}", "{Year}", "{Season}", "{Episode}", "{Resolution}",
                "{Source}", "{Video_Codec}", "{HDR}", "{Audio_Codec}", "{Audio}", "{Channels}", "{Group}", "{ext}"]
        tag_row = QHBoxLayout()
        tag_row.setSpacing(6)
        for t in tags:
            b = PushButton(t, content)
            b.setFixedHeight(28)
            b.clicked.connect(lambda _, x=t: self._insert_tag(x))
            tag_row.addWidget(b)
        form.addRow("插入标签", tag_row)

        self.preview_label = CaptionLabel("", content)
        form.addRow("预览", self.preview_label)

        save_btn = PrimaryPushButton("保存设置", content)
        save_btn.clicked.connect(self._on_save)
        form.addRow("", save_btn)

        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll)
        self._update_preview()

    def _insert_tag(self, tag):
        text = self.template_edit.text()
        self.template_edit.setText(text + tag)
        self._update_preview()

    def _update_preview(self):
        tpl = self.template_edit.text() or ""
        out = tpl
        for k, v in SAMPLE.items():
            out = out.replace(k, v)
        out = re.sub(r"\.{2,}", ".", out)
        out = re.sub(r" {2,}", " ", out)
        self.preview_label.setText(out.strip(" .-") or "（空模板）")

    def _on_save(self):
        cfg = self.win.config
        cfg.set("tmdb_api_key", self.key_edit.text().strip())
        cfg.set("tmdb_language", self.lang_combo.currentText())
        cfg.set("proxy_enabled", self.proxy_switch.isChecked())
        cfg.set("proxy_host", self.proxy_host.text().strip())
        cfg.set("rules_path", self.rules_edit.text().strip())
        cfg.set("options_path", self.options_edit.text().strip())
        cfg.set("theme", self.theme_combo.currentText())
        cfg.set("template", self.template_edit.text().strip())
        cfg.set("analyze_engine", self.engine_combo.currentText())
        cfg.set("mediainfo_path", self.mediainfo_path.text().strip())
        cfg.set("enable_tmdb_cache", self.cache_switch.isChecked())
        cfg.set("tmdb_cache_hours", int(self.cache_hours.text().strip() or "72"))
        cfg.set("folder_language", self.folder_lang_combo.currentText())
        self.win._apply_theme()
        self.win.notify("success", "已保存", "设置已保存", self)


class HistoryInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        self.win = main_window
        self._init_ui()
        self.refresh()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)
        top = QHBoxLayout()
        title = StrongBodyLabel("历史记录", self)
        title.setStyleSheet("font-size: 24px; font-weight: 700;")
        refresh_btn = PushButton("刷新", self)
        refresh_btn.clicked.connect(self.refresh)
        top.addWidget(title)
        top.addStretch(1)
        top.addWidget(refresh_btn)
        layout.addLayout(top)

        self.table = TableWidget(self)
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["时间", "旧文件名", "新文件名", "操作"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        layout.addWidget(self.table, 1)

    def refresh(self):
        log_path = Path(self.win.config.get("log_path"))
        self.table.setRowCount(0)
        if not log_path.exists():
            return
        try:
            data = json.loads(log_path.read_text(encoding="utf-8"))
        except Exception:
            return
        entries = data.get("entries", [])
        self.table.setRowCount(len(entries))
        for row, e in enumerate(entries):
            self.table.setItem(row, 0, QTableWidgetItem(data.get("created", "")))
            self.table.setItem(row, 1, QTableWidgetItem(Path(e.get("old", "")).name))
            self.table.setItem(row, 2, QTableWidgetItem(Path(e.get("new", "")).name))
            self.table.setItem(row, 3, QTableWidgetItem("重命名"))


class LogInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        self.win = main_window
        self._init_ui()
        self.refresh()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)
        top = QHBoxLayout()
        title = StrongBodyLabel("日志", self)
        title.setStyleSheet("font-size: 24px; font-weight: 700;")
        clear_btn = PushButton("清空", self)
        clear_btn.clicked.connect(self._on_clear)
        refresh_btn = PushButton("刷新", self)
        refresh_btn.clicked.connect(self.refresh)
        top.addWidget(title)
        top.addStretch(1)
        top.addWidget(refresh_btn)
        top.addWidget(clear_btn)
        layout.addLayout(top)

        self.level_combo = ComboBox(self)
        self.level_combo.addItems(["全部", "INFO", "WARNING", "ERROR"])
        self.level_combo.currentIndexChanged.connect(self.refresh)
        export_btn = PushButton("导出", self)
        export_btn.clicked.connect(self._on_export)
        top.addWidget(self.level_combo)
        top.addWidget(export_btn)

        self.text = QTextEdit(self)
        self.text.setReadOnly(True)
        layout.addWidget(self.text, 1)

    def refresh(self):
        path = Path(self.win.config.get("app_log_path"))
        self.text.clear()
        if not path.exists():
            return
        level = self.level_combo.currentText()
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        if level != "全部":
            lines = [ln for ln in lines if f"[{level}]" in ln]
        self.text.setPlainText("\n".join(lines))

    def _on_clear(self):
        path = Path(self.win.config.get("app_log_path"))
        if path.exists():
            path.write_text("", encoding="utf-8")
        self.text.clear()

    def _on_export(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出日志", str(Path.home() / "Documents" / "Renamer" / "app.log"), "文本文件 (*.log *.txt)")
        if path:
            Path(path).write_text(self.text.toPlainText(), encoding="utf-8")


class AboutInterface(QWidget):
    def __init__(self, main_window: MainWindow):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        card = CardWidget(self)
        inner = QVBoxLayout(card)
        inner.setSpacing(8)
        title = StrongBodyLabel(f"{APP_NAME} - 影视重命名助手", card)
        title.setStyleSheet("font-size: 22px; font-weight: 700;")
        desc = BodyLabel("基于 guessit + TMDB + ffprobe 的视频重命名工具。", card)
        link = BodyLabel("规则仓库: https://github.com/Hy360032/my-symedia-rule", card)
        inner.addWidget(title)
        inner.addWidget(desc)
        inner.addWidget(link)
        layout.addWidget(card)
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
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
