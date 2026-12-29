import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import renamer


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.history = self.root / 'data' / 'rename_log.json'
        self.logs = []

    def wait_workbench(self, home):
        from PySide6.QtTest import QTest
        for _ in range(500):
            if home._batch is None:
                return
            QTest.qWait(10)
        self.fail("workbench did not finish")

    def report(self, level, message):
        self.logs.append((level, message))

    def plan(self, a, b, subs=False):
        def row(ext):
            old, new = self.root / (a + ext), self.root / (b + ext)
            old.write_bytes(b'payload')
            return dict(old=str(old), new=str(new))
        return [dict(row('.mkv'), subs=[row('.zh.ass')] if subs else [])]

    def apply(self, plan):
        return renamer.apply_plan(plan, self.history, self.report)

    def test_recognition_without_external_files(self):
        self.assertEqual(renamer.load_recognition(), ([], {}))
        for name, expected in (('The.Matrix.1999.1080p.BluRay.mkv', ('movie', None, None)),
                               ('Slow.Horses.S02E09.1080p.mkv', ('episode', 2, 9)),
                               ('流人 第二季 第九集.mkv', ('episode', 2, 9))):
            (self.root / name).touch()
            meta = renamer.parse_one(name, *renamer.load_recognition())
            self.assertEqual((meta['type'], meta['season'], meta['episode']), expected)
        with patch.object(renamer, 'probe_any', return_value={'video_codec_raw': 'hevc'}):
            plan = renamer.plan_renames(self.root)
        self.assertEqual(len(plan), 3)
        self.assertFalse(any('error' in row for row in plan), plan)

    def test_external_recognition_is_opt_in(self):
        rules = self.root / 'extra.txt'
        rules.write_text('Slow Horses => {[tmdbid=95480;type=tv;s=2;e=9]}', encoding='utf-8')
        options = self.root / 'extra.yaml'
        options.write_text('expected_title: [Slow Horses]', encoding='utf-8')
        name = 'Slow Horses.mkv'
        self.assertIsNone(renamer.parse_one(name, *renamer.load_recognition())['lock'])
        loaded = renamer.load_recognition(rules, options)
        self.assertEqual(loaded[1], {'expected_title': ['Slow Horses']})
        self.assertEqual(renamer.parse_one(name, *loaded)['lock']['tmdbid'], 95480)
        with self.assertRaisesRegex(RuntimeError, '找不到规则文件'):
            renamer.load_recognition(self.root / 'missing.txt')

    def test_old_default_path_migrates_but_custom_path_survives(self):
        from renamer_clone import Config
        with patch.object(Config, 'PATH', self.root / 'settings.json'):
            Config.PATH.write_text(json.dumps({'rules_path': 'custom_words.txt', 'options_path': 'own.yaml'}))
            cfg = Config()
            self.assertEqual(cfg.get('rules_path'), '')
            self.assertEqual(cfg.get('options_path'), 'own.yaml')
            cfg.set('rules_path', 'custom_words.txt')
            self.assertEqual(Config().get('rules_path'), 'custom_words.txt')

    def test_multiple_batches_and_undo(self):
        self.assertEqual(self.apply(self.plan('a', 'b', subs=True))['changed'], 2)
        self.assertEqual(self.apply(self.plan('c', 'd'))['changed'], 1)
        history = renamer.read_history(self.history)
        self.assertEqual([len(b['entries']) for b in history], [2, 1])
        self.assertNotEqual(history[0]['id'], history[1]['id'])
        self.assertEqual(history[0]['entries'][1]['kind'], '字幕')
        self.assertEqual(renamer.undo(self.history, self.report)['changed'], 1)
        self.assertTrue((self.root / 'c.mkv').is_file())
        self.assertTrue((self.root / 'b.zh.ass').is_file())
        self.assertEqual(renamer.undo(self.history, self.report)['changed'], 2)
        self.assertTrue((self.root / 'a.zh.ass').is_file())
        self.assertEqual(renamer.undo(self.history, self.report)['changed'], 0)
        self.assertTrue(all(e['undone'] for b in renamer.read_history(self.history) for e in b['entries']))

    def test_undo_recovers_moved_video_and_closes_partial_batch(self):
        self.apply(self.plan('prior', 'prior-new'))
        self.apply(self.plan('a', 'b', subs=True) + self.plan('c', 'd'))
        moved = self.root / 'nested'
        moved.mkdir()
        for name in ('b.mkv', 'b.zh.ass'):
            (self.root / name).rename(moved / name)
        (self.root / 'c.mkv').write_bytes(b'occupied')
        result = renamer.undo(self.history, self.report, folder=self.root)
        self.assertEqual((result['changed'], result['skipped']), (2, 1))
        self.assertTrue((self.root / 'a.zh.ass').is_file())
        self.assertEqual((self.root / 'c.mkv').read_bytes(), b'occupied')
        latest = renamer.read_history(self.history)[-1]
        self.assertTrue(latest['undo_closed'])
        self.assertFalse(latest['entries'][-1].get('undone'))
        self.assertEqual(renamer.undo(self.history, self.report, folder=self.root)['changed'], 1)
        self.assertTrue((self.root / 'd.mkv').is_file())

    def test_undo_does_not_guess_between_duplicate_names(self):
        self.apply(self.plan('a', 'b'))
        first, second = (self.root / d for d in ('first', 'second'))
        first.mkdir()
        second.mkdir()
        (self.root / 'b.mkv').rename(first / 'b.mkv')
        (second / 'b.mkv').write_bytes(b'unrelated')
        self.assertEqual(renamer.undo(self.history, self.report, folder=self.root)['changed'], 0)
        self.assertFalse(renamer.read_history(self.history)[-1].get('undo_closed'))
        self.assertTrue(any('多个同名' in msg for _, msg in self.logs))

    def test_collision_preserves_target_and_skips_subtitle(self):
        plan = self.plan('a', 'b', subs=True)
        target = self.root / 'b.mkv'
        target.write_bytes(b'existing')
        self.assertEqual(self.apply(plan)['skipped'], 2)
        self.assertEqual(target.read_bytes(), b'existing')
        self.assertTrue((self.root / 'a.zh.ass').is_file())
        self.assertFalse(self.history.exists())
        self.assertTrue(any('目标文件已存在' in msg for _, msg in self.logs))

    def test_legacy_batch_is_retained(self):
        self.history.parent.mkdir()
        self.history.write_text(json.dumps({'created': '2026-01-01', 'entries': [{'old': 'old.mkv', 'new': 'new.mkv'}]}))
        self.apply(self.plan('a', 'b'))
        self.assertEqual(renamer.read_history(self.history)[0]['id'], 'legacy')
        self.assertEqual(len(renamer.read_history(self.history)), 2)

    def test_failed_history_save_restores_files(self):
        plan = self.plan('a', 'b', subs=True)
        with patch.object(renamer, '_save_history', side_effect=PermissionError('write denied')):
            with self.assertRaises(PermissionError):
                self.apply(plan)
        self.assertTrue((self.root / 'a.mkv').is_file())
        self.assertTrue((self.root / 'a.zh.ass').is_file())
        self.assertFalse((self.root / 'b.mkv').exists())

    def test_corrupt_history_blocks_before_renaming(self):
        self.history.parent.mkdir()
        self.history.write_text('broken')
        with self.assertRaises(ValueError):
            self.apply(self.plan('a', 'b'))
        self.assertTrue((self.root / 'a.mkv').is_file())
        self.assertEqual(self.history.read_text(), 'broken')

    def test_gui_archive_folder_round_trip(self):
        from renamer_clone import HomeInterface

        plan = self.plan('source03', 'unused03', subs=True) + self.plan('source04', 'unused04')
        home = SimpleNamespace(suffix_edit=SimpleNamespace(text=lambda: ''),
                               win=SimpleNamespace(config={'template': '{Title_CN}.{Year}.{Season}{Episode}{ext}'}))
        title = '不为人知的故事'
        folder = self.root / f'{title} (2026) {{tmdb-292044}}' / 'Season 01'
        for episode, item in enumerate(plan, 3):
            item.update(title_cn=title, tmdbid=292044,
                        parsed={'year': 2026, 'season': 1, 'episode': episode},
                        probed={'video_codec_raw': 'hevc'})
            HomeInterface._rerender_item(home, item)
            self.assertEqual(Path(item['new']), folder / f'{title}.2026.S01E{episode:02d}.mkv')
        self.assertFalse(folder.exists())
        self.assertEqual(self.apply(plan)['changed'], 3)
        self.assertEqual(len(list(folder.iterdir())), 3)
        self.assertEqual(renamer.media_folder(plan[0]['new'], title, 2026, 292044), folder)
        self.assertEqual(renamer.undo(self.history, self.report)['changed'], 3)
        self.assertTrue((self.root / 'source03.zh.ass').is_file())
        self.assertTrue((self.root / 'source04.mkv').is_file())
        self.assertFalse(folder.exists())
        self.assertFalse(folder.parent.exists())

    def test_undo_archive_cleanup_only_removes_new_empty_directories(self):
        for case in ('empty', 'preexisting', 'nonempty', 'legacy', 'replaced'):
            with self.subTest(case=case):
                root = self.root / case
                root.mkdir()
                history = root / 'history.json'
                video = root / 'episode.mkv'
                video.write_bytes(b'episode')
                series = root / 'Series'
                season = series / 'Season 1'
                if case == 'preexisting':
                    series.mkdir()
                destination = season / video.name
                plan = [{'old': str(video), 'new': str(destination), 'subs': [], 'wrap_folder': True}]
                self.assertEqual(renamer.apply_plan(plan, history, self.report)['changed'], 1)
                if case == 'nonempty':
                    (season / 'unrelated.txt').write_bytes(b'keep')
                if case == 'legacy':
                    batches = renamer.read_history(history)
                    batches[0].pop('created_dirs')
                    renamer._save_history(history, batches)
                if case == 'replaced':
                    previous = root / 'previous-season'
                    season.rename(previous)
                    season.mkdir()
                    (previous / video.name).rename(destination)
                result = renamer.undo(history, self.report)
                self.assertEqual((result['changed'], result['failed']), (1, 0))
                self.assertEqual(video.read_bytes(), b'episode')
                self.assertEqual(series.exists(), case != 'empty')
                self.assertEqual(season.exists(), case in ('nonempty', 'legacy', 'replaced'))
                if case == 'nonempty':
                    self.assertEqual((season / 'unrelated.txt').read_bytes(), b'keep')

    def test_archive_custom_templates_and_movie_without_season(self):
        from renamer_clone import HomeInterface

        home = SimpleNamespace(suffix_edit=SimpleNamespace(text=lambda: ''),
                               win=SimpleNamespace(config={'folder_template': '{title_en} - {year}',
                                                           'season_template': '第{season}季'}))
        for kind, season, expected in (('movie', 1, ('Example - 2026',)),
                                       ('tv', 2, ('Example - 2026', '第2季')),
                                       ('tv', 0, ('Example - 2026', '第0季')),
                                       ('tv', None, ('Example - 2026',))):
            item = self.plan('source', 'unused')[0]
            item.update(title_cn='示例', title_en='Example', tmdbid=292044,
                        parsed={'year': 2026, 'season': season, 'matched_type': kind},
                        probed={'video_codec_raw': 'hevc'})
            HomeInterface._rerender_item(home, item)
            self.assertEqual(Path(item['new']).parent, self.root.joinpath(*expected))
        with self.assertRaises(ValueError):
            renamer.media_folder(self.root / 'source.mkv', 'Example', template='{unknown}')

    def test_gui_release_group_replaces_original_and_survives_rerender(self):
        from renamer_clone import HomeInterface

        item = self.plan('episode-OLD', 'unused', subs=True)[0]
        item.update(title_cn='不为人知的故事',
                    parsed=dict(year=2026, season=1, episode=3, release_group='OLD'),
                    probed=dict(resolution='2160p', video_codec_raw='hevc', audio_codec_raw='aac'))
        field = SimpleNamespace(text=lambda: '-SQFY')
        empty = SimpleNamespace(text=lambda: '')
        home = SimpleNamespace(suffix_edit=field, name_edit=empty, year_edit=empty,
                               season_spin=empty, offset_spin=empty, plan=[item],
                               win=SimpleNamespace(config={}))
        home._rerender_item = lambda item: HomeInterface._rerender_item(home, item)
        HomeInterface._apply_overrides(home)
        name = Path(item['new']).name
        self.assertTrue(name.startswith('不为人知的故事.2026.S01E03.2160p.'))
        self.assertTrue(name.endswith('-SQFY.mkv'))
        self.assertNotIn('OLD', name)
        self.assertEqual(Path(item['subs'][0]['new']).name, Path(name).stem + '.zh.ass')
        HomeInterface._apply_tmdb_pick(home, item, dict(title_cn='新片名', media_type='tv'))
        self.assertTrue(Path(item['new']).name.endswith('-SQFY.mkv'))
        field.text = lambda: 'SQFY'
        home._rerender_item(item)
        self.assertTrue(Path(item['new']).name.endswith('-SQFY.mkv'))
        field.text = lambda: ''
        home._rerender_item(item)
        self.assertTrue(Path(item['new']).name.endswith('-OLD.mkv'))

    def test_shared_tags_render_in_file_and_folder(self):
        fields = dict(title_cn='盗梦空间', title_en='Inception', year=2010, tmdbid=272,
                      videoFormat='2160p', releaseGroup='SQFY')
        template = '{Title_CN}{year_tag}{tmdb_tag}.{Resolution}-{Group}'
        expected = '盗梦空间 (2010) {tmdb-272}.2160p-SQFY'
        self.assertEqual(renamer.render_filename(template, fields, '.mkv'), expected + '.mkv')
        self.assertEqual(renamer.media_folder(self.root / 'original.mkv', '盗梦空间', 2010, 272,
                                              template=template, fields=fields).name, expected)

    def test_custom_template_and_release_group(self):
        fields = {'title': '片名:特别篇', 'en_title': 'English', 'season': 'S01',
                  'episode': 'E03', 'releaseGroup': 'OLD', 'fps': '24fps'}
        render = renamer.render_filename
        self.assertEqual(render('{zh_title}.{Season}{Episode}.{fps}-{Group}{ext}', fields, '.mkv', 'SQFY'),
                         '片名_特别篇.S01E03.24fps-SQFY.mkv')
        self.assertEqual(render('{Title_EN}', fields, '.mkv', 'SQFY'), 'English-SQFY.mkv')
        self.assertEqual(render('{Title_EN}-{Group}{ext}', {'en_title': 'CON'}, '.mkv'), '_CON.mkv')
        with self.assertRaises(ValueError):
            render('{Typo}', fields, '.mkv')

    def test_duplicate_target_blocks_both_rows(self):
        plan = self.plan('a', 'same', subs=True) + self.plan('b', 'same', subs=True)
        self.assertEqual(set(renamer.batch_conflicts(plan)), {0, 1})
        self.assertEqual(self.apply(plan)['skipped'], 4)
        self.assertTrue((self.root / 'a.mkv').exists())
        self.assertTrue((self.root / 'b.zh.ass').exists())
        self.assertFalse((self.root / 'same.mkv').exists())

    def test_gui_double_click_only_previews_row(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from renamer_clone import QApplication, HomeInterface, MessageBoxBase, PlainTextEdit, StrongBodyLabel

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        seen = []
        win = SimpleNamespace(config={'suffix': ''}, notify=lambda *args: self.fail('unexpected toast'))
        home = HomeInterface(win)
        home.resize(900, 650)
        home.show()
        home.plan = self.plan('old', 'new', subs=True)
        home.plan[0].update(parsed=dict(season=1, episode=3, source='web-dl'),
                            probed=dict(video_codec_raw='hevc', audio_codec_raw='aac', audio_channels='2.0'))
        home._fill_table(home.plan)

        def inspect_dialog(dialog):
            self.assertIs(dialog.buttonLayout.itemAt(0).widget(), dialog.yesButton)
            self.assertEqual(dialog.yesButton.text(), "复制内容")
            with patch.object(QApplication, "clipboard") as clipboard, patch.object(dialog, "accept") as accept:
                dialog.yesButton.click()
                clipboard.return_value.setText.assert_called_once_with(dialog.findChild(PlainTextEdit).toPlainText())
                accept.assert_not_called()
            seen.append((dialog.findChild(StrongBodyLabel).text(), dialog.cancelButton.text(),
                         [(f.toPlainText(), f.isReadOnly()) for f in dialog.findChildren(PlainTextEdit)]))
            return 0

        with patch.object(MessageBoxBase, 'exec', inspect_dialog), patch.object(home, '_edit_video') as edit:
            for column in range(7):
                home.table.cellDoubleClicked.emit(0, column)
            edit.assert_not_called()
        expected = [('原文件名', 'old.mkv'), ('集数', 'S01E03'), ('来源', 'WEB-DL'),
                    ('编码', 'HEVC'), ('音频', 'AAC 2.0'), ('新文件名', 'new.mkv'), ('状态', '待改名')]
        self.assertEqual(seen, [(title, '关闭', [(text, True)]) for title, text in expected])
        home.close()
        self.assertTrue((self.root / 'old.mkv').exists())
        self.assertTrue((self.root / 'old.zh.ass').exists())
        self.assertFalse((self.root / 'new.mkv').exists())

    def test_cell_preview_drag_only_moves_owner_from_title_bar(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from renamer_clone import QApplication, CellPreviewDialog, FluentWindow

        app = QApplication.instance() or QApplication([])
        owner = FluentWindow()
        owner.setMicaEffectEnabled(False)
        owner.resize(900, 650)
        owner.show()
        dialog = CellPreviewDialog(owner)
        dialog.show()
        app.processEvents()
        bar = owner.titleBar
        for target, cursor, moves in (
            (dialog.windowMask, bar.mapToGlobal(QPoint(250, 20)), True),
            (dialog.windowMask, bar.closeBtn.mapToGlobal(bar.closeBtn.rect().center()), False),
            (dialog.windowMask, owner.mapToGlobal(QPoint(20, 150)), False),
            (dialog.widget, dialog.widget.mapToGlobal(QPoint(10, 10)), False),
        ):
            with self.subTest(target=target.objectName(), moves=moves):
                initial, panel = owner.pos(), dialog.widget.pos()
                shift = QPoint(36, 23)
                for kind, position, button, held in (
                    (QEvent.MouseButtonPress, cursor, Qt.LeftButton, Qt.LeftButton),
                    (QEvent.MouseMove, cursor + shift, Qt.NoButton, Qt.LeftButton),
                    (QEvent.MouseButtonRelease, cursor + shift, Qt.LeftButton, Qt.NoButton),
                ):
                    event = QMouseEvent(kind, QPointF(target.mapFromGlobal(position)), QPointF(position), button, held, Qt.NoModifier)
                    QApplication.sendEvent(target, event)
                self.assertEqual(owner.pos(), initial + shift if moves else initial)
                self.assertEqual(dialog.widget.pos(), panel)
        dialog.hide()
        owner.close()

    def test_slow_mount_keeps_ui_responsive_and_blocks_duplicate_writes(self):
        import threading
        from PySide6.QtCore import QTimer
        from PySide6.QtTest import QTest
        from renamer_clone import QApplication, HomeInterface

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        def noop(*args, **kwargs):
            pass
        page = SimpleNamespace(refresh=noop)
        win = SimpleNamespace(config={"log_path": str(self.history)}, notify=noop, log=noop,
                              log_error=lambda exc: self.fail(str(exc)), history=page, log_page=page)
        home = HomeInterface(win)
        home.plan = [self.plan(f"episode-{i}", f"renamed-{i}")[0] for i in range(22)]
        for item in home.plan:
            item["probed"] = {"video_codec_raw": "avc"}
        home._preview_source = home._source_key()
        home._preview_controls = home._control_values()
        started = threading.Event()
        release = threading.Event()
        main_thread = threading.get_ident()
        threads = []
        rename = renamer._rename_file

        def slow_rename(old, new):
            threads.append(threading.get_ident())
            started.set()
            if not release.wait(3):
                raise OSError("UI did not release the worker")
            rename(old, new)

        beats = []
        timer = QTimer()
        timer.timeout.connect(lambda: beats.append(home.status_label.text()))
        with patch.object(renamer, "_rename_file", slow_rename):
            try:
                timer.start(10)
                home._on_apply()
                self.assertTrue(started.wait(2))
                home._on_apply()
                home._on_undo()
                QTest.qWait(150)
                self.assertGreater(len(beats), 2)
                self.assertIn("1/22", home.status_label.text())
                self.assertFalse(home.apply_btn.isEnabled())
                self.assertFalse(home.undo_btn.isEnabled())
                self.assertFalse(home.acceptDrops())
            finally:
                release.set()
                timer.stop()
            self.wait_workbench(home)
            self.assertEqual(len(threads), 22)
            self.assertEqual(len(renamer.read_history(self.history)), 1)
            self.assertTrue(home.apply_btn.isEnabled())
            self.assertTrue(home.acceptDrops())
            home._on_undo()
            self.wait_workbench(home)
        self.assertNotIn(main_thread, threads)
        self.assertEqual(len(threads), 44)
        self.assertTrue(all(Path(row["old"]).exists() for row in home.plan))

    def test_gui_rename_progress_tracks_actual_outcomes(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from renamer_clone import QApplication, HomeInterface

        app = QApplication.instance() or QApplication([])
        def noop(*args, **kwargs):
            pass
        page = SimpleNamespace(refresh=noop)
        win = SimpleNamespace(config={'suffix': '', 'log_path': str(self.history)},
                              notify=noop, log=noop, log_error=lambda exc: self.fail(str(exc)), history=page, log_page=page)
        home = HomeInterface(win)
        home.plan = self.plan('a', 'b', subs=True) + self.plan('c', 'd')
        for item in home.plan:
            item.update(probed={'video_codec_raw': 'hevc'})
        (self.root / 'd.mkv').touch()
        home._preview_source = home._source_key()
        home._preview_controls = home._control_values()
        home._fill_table(home.plan)
        self.assertEqual([home.table.item(i, 6).text() for i in range(2)], ['待改名', '命名冲突'])
        home._on_apply()
        self.wait_workbench(home)
        self.assertEqual([home.table.item(i, 6).text() for i in range(2)], ['已改名', '已跳过'])
        home.folder_edit.setText(str(self.root))
        home._on_undo()
        self.wait_workbench(home)
        self.assertEqual(home.table.item(0, 6).text(), '已撤销')
        self.assertTrue((self.root / 'a.zh.ass').exists())

    def test_gui_preview_logs_one_summary_and_groups_repeated_failures(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from renamer_clone import QApplication, HomeInterface

        app = QApplication.instance() or QApplication([])
        def log(message, level='INFO', **_):
            self.report(level, message)

        home = HomeInterface(SimpleNamespace(config={'suffix': ''}, notify=lambda *_: None, log=log))
        normal = [dict(old=str(self.root / f'normal-{i}.mkv'),
                       new=str(self.root / f'renamed-{i}.mkv'), subs=[],
                       probed={'video_codec_raw': 'hevc'}, status='matched') for i in range(2)]
        repeated_reason = '媒体信息读取失败'
        separate_reason = '文件格式不受支持'
        issues = [dict(old=str(self.root / f'issue-{i}.mkv'), error=reason)
                  for i, reason in enumerate((repeated_reason, repeated_reason, separate_reason))]

        home._finish_preview(normal + issues)
        self.wait_workbench(home)

        self.assertEqual(home.table.rowCount(), 5)
        info = [message for level, message in self.logs if level == 'INFO']
        self.assertEqual(len(info), 1, self.logs)
        self.assertIn('预览', info[0])
        self.assertRegex(info[0], r'共\s*5\s*个')
        self.assertRegex(info[0], r'需处理\s*3\b')
        self.assertRegex(info[0], r'可(?:执行|重命名)\s*2\b')
        for item in normal:
            for field in ('old', 'new'):
                self.assertTrue(all(Path(item[field]).name not in message for _, message in self.logs), self.logs)
        errors = [message for level, message in self.logs if level == 'ERROR']
        self.assertEqual(len(errors), 2, self.logs)
        for reason in (repeated_reason, separate_reason):
            self.assertEqual(sum(reason in message for message in errors), 1, errors)
        grouped = next(message for message in errors if repeated_reason in message)
        self.assertRegex(grouped, r'(?<!\d)2\s*(?:个|项|条)|[×x]\s*2\b')
        self.assertTrue(any(Path(item['old']).name in grouped for item in issues[:2]), grouped)

    def test_gui_file_action_logs_batches_and_preserves_history(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from renamer_clone import QApplication, HistoryInterface, HomeInterface

        app = QApplication.instance() or QApplication([])
        def log(message, level='INFO', **_):
            self.report(level, message)

        win = SimpleNamespace(config={'suffix': '', 'log_path': str(self.history)},
                              notify=lambda *_: None, log=log, log_error=lambda exc: self.fail(str(exc)),
                              log_page=SimpleNamespace(refresh=lambda: None))
        win.history = HistoryInterface(win)
        home = HomeInterface(win)
        home.plan = self.plan('original-a', 'target-a', subs=True) + self.plan('original-b', 'target-b')
        for item in home.plan:
            item.update(probed={'video_codec_raw': 'hevc'})
        entries = [home.plan[0], *home.plan[0]['subs'], home.plan[1]]
        expected_pairs = {(item['old'], item['new']) for item in entries}

        home._run_file_action('重命名', renamer.apply_plan, home.plan, self.history)
        self.wait_workbench(home)
        self.assertEqual(len(win.history.row_batches), 1)
        self.assertEqual(win.history.table.rowCount(), 2)
        batches = renamer.read_history(self.history)
        self.assertEqual(len(batches), 1)
        self.assertEqual({(entry['old'], entry['new']) for entry in batches[0]['entries']}, expected_pairs)
        self.assertTrue(all(not Path(old).exists() and Path(new).exists() for old, new in expected_pairs))

        home._run_file_action('撤销', renamer.undo, self.history)
        self.wait_workbench(home)
        self.assertEqual(len(win.history.row_batches), 1)
        self.assertEqual(win.history.table.rowCount(), 2)
        self.assertTrue(all(entry.get('undone') for entry in renamer.read_history(self.history)[0]['entries']))
        self.assertTrue(all(Path(old).exists() and not Path(new).exists() for old, new in expected_pairs))
        self.assertEqual([level for level, _ in self.logs], ['INFO', 'INFO'], self.logs)
        for (_, message), action in zip(self.logs, ('重命名', '撤销')):
            self.assertIn(action, message)
            self.assertRegex(message, r'成功\s*3\b')
            self.assertRegex(message, r'跳过\s*0\b')
            self.assertRegex(message, r'失败\s*0\b')
            for old, new in expected_pairs:
                self.assertNotIn(Path(old).name, message)
                self.assertNotIn(Path(new).name, message)

    def test_hundred_part_episodes_preview_with_one_tmdb_lookup(self):
        from threading import Event
        from PySide6.QtTest import QTest
        from renamer_clone import QApplication, HomeInterface

        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QApplication.instance() or QApplication([])
        folder = self.root / '【喜羊羊与灰太狼之给快乐加油】（老版）全100集'
        folder.mkdir()
        files = [folder / f'P{ep}-{ep}-单集标题.mp4' for ep in range(1, 101)]
        for file in files:
            file.touch()
        cfg = SimpleNamespace(get={'suffix': '', 'tmdb_api_key': 'test'}.get, set=lambda *_: None)
        win = SimpleNamespace(config=cfg, notify=lambda *_: None, log=lambda *a, **k: None,
                              log_error=lambda exc: self.fail(str(exc)))
        home = HomeInterface(win)
        polling = Event()
        def probe(*args, **kwargs):
            self.assertTrue(polling.wait(2))
            return {'video_codec_raw': 'hevc'}
        pick = {'title_cn': '喜羊羊与灰太狼之给快乐加油', 'original_title': 'Happy',
                'tmdbid': 123, 'media_type': 'tv', 'year': '2011'}
        with patch.object(home, '_apply_proxy'), patch.object(renamer, 'probe_any', side_effect=probe), \
                patch.object(renamer, 'resolve_title_cn', return_value={'status': 'matched', 'pick': pick}) as search:
            home._import_selection(files=list(map(str, files)))
            self.assertIsNotNone(home._batch)
            QTest.qWait(50)
            polling.set()
            for _ in range(500):
                if home._batch is None:
                    break
                QTest.qWait(10)
            self.assertIsNone(home._batch)
            search.assert_called_once()
        self.assertEqual(home.table.rowCount(), 100)
        self.assertEqual(home.table.item(99, 1).text(), 'S01E100')
        self.assertTrue(all(home.table.item(i, 6).text() == '待改名' for i in range(100)))
        self.assertTrue(all(file.exists() for file in files))

    def test_import_search_preview_never_reuses_previous_batch(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from renamer_clone import QApplication, HomeInterface

        app = QApplication.instance() or QApplication([])
        def noop(*args, **kwargs):
            pass
        cfg = SimpleNamespace(get={'suffix': '-SQFY', 'tmdb_api_key': 'test',
                                   'log_path': str(self.history)}.get, set=noop)
        page = SimpleNamespace(refresh=noop)
        win = SimpleNamespace(config=cfg, notify=noop, log=noop,
                              log_error=lambda exc: self.fail(str(exc)), history=page, log_page=page)
        home = HomeInterface(win)
        first_dir = self.root / 'first'
        first_dir.mkdir()
        first = first_dir / '勋章另一面.2024.S02E01.mkv'
        second = self.root / '不为人知的故事.2025.S01E03.mkv'
        for source in (first, second):
            source.write_bytes(b'video')
        from PySide6.QtTest import QTest
        def wait_batch():
            for _ in range(300):
                if home._batch is None:
                    return
                QTest.qWait(10)
            self.fail('background preview did not finish')

        def identify(token, parsed):
            if '勋章' in parsed['original_name']:
                return {'status': 'matched', 'pick': dict(title_cn='勋章另一面', media_type='tv', year='2024', tmdbid=123)}
            return {'status': 'matched', 'pick': dict(title_cn='不为人知的故事', media_type='tv', year='2026', tmdbid=292044)}
        with patch.object(home, '_apply_proxy'), patch.object(home, '_apply_source_inference'), \
                patch.object(renamer, 'probe_any', return_value={'video_codec_raw': 'hevc'}), \
                patch.object(renamer, 'resolve_title_cn', side_effect=identify) as search:
            home._import_selection(folder=str(first_dir))
            wait_batch()
            self.assertEqual(home._control_values()[:3], ('勋章另一面', '2024', '2'))
            home._on_apply()
            self.wait_workbench(home)
            self.assertFalse(first.exists())
            home.offset_spin.setText('8')
            home._import_selection(files=[str(second)])
            wait_batch()
            self.assertEqual(search.call_count, 2)
            self.assertEqual(home._control_values(), ('不为人知的故事', '2026', '1', '', '-SQFY'))
            self.assertEqual(home.table.item(0, 6).text(), '待改名')
            destination = Path(home.plan[0]['new'])
            self.assertIn('不为人知的故事 (2026) {tmdb-292044}', destination.parts)
            self.assertIn('.2026.S01E03.', destination.name)
            self.assertTrue(second.exists())
            with patch('renamer_clone.TMDBManualSearchDialog') as dialog:
                dialog.return_value.get_selected.return_value = dict(title_cn='正确剧名', media_type='tv', year='2027', tmdbid=777)
                home._on_search_tmdb()
                dialog.return_value._on_search.assert_called_once_with()
                self.assertEqual(home.table.item(0, 5).text(), Path(home.plan[0]["new"]).name)
            self.assertEqual(home._control_values()[:3], ('正确剧名', '2027', '1'))
            home.offset_spin.setText('1')
            home._on_apply()
            self.wait_workbench(home)
            self.assertTrue(second.exists())
            home.preview_btn.click()
            home.preview_btn.click()
            wait_batch()
            self.assertEqual(search.call_count, 2)
            self.assertEqual(home.table.item(0, 1).text(), 'S01E04')
            destination = Path(home.plan[0]['new'])
            self.assertIn('正确剧名 (2027) {tmdb-777}', destination.parts)
            home._on_apply()
            self.wait_workbench(home)
            self.assertFalse(second.exists())
            self.assertTrue(destination.exists())

    def test_matched_title_updates_existing_archive_and_preview(self):
        from renamer_clone import HomeInterface

        root = self.root / '给快乐加油 (2011) {tmdb-121080}'
        season = root / 'Season 1'
        season.mkdir(parents=True)
        video = season / '给快乐加油.2011.S01E01.480p-SQFY.mp4'
        video.write_bytes(b'video')
        home = SimpleNamespace(suffix_edit=SimpleNamespace(text=lambda: '-PF'),
                               win=SimpleNamespace(config={'tv_file_template': '{title}.{year}.{season_episode}-{releaseGroup}{fileExt}'}))
        item = dict(old=str(video), title_cn='喜羊羊与灰太狼之给快乐加油', tmdbid=121080,
                    status='matched', parsed=dict(type='episode', season=1, episode=1, year=2011),
                    probed=dict(video_codec_raw='avc'), subs=[])
        HomeInterface._rerender_item(home, item)
        expected = self.root / '喜羊羊与灰太狼之给快乐加油 (2011) {tmdb-121080}' / 'Season 1' / '喜羊羊与灰太狼之给快乐加油.2011.S01E01-PF.mp4'
        self.assertEqual(Path(item['new']), expected)
        self.assertTrue(video.is_file())
        self.assertEqual(self.apply([item])['failed'], 0)
        self.assertTrue(expected.is_file())
        self.assertFalse(root.exists())
        self.assertEqual(renamer.undo(self.history, self.report)['failed'], 0)
        self.assertTrue(video.is_file())

    def test_archive_folder_repair_preserves_names_and_undo(self):
        from renamer_clone import HomeInterface

        root = self.root / '(2026) {tmdb-341510}'
        (root / 'Season 1').mkdir(parents=True)
        first = root / 'Season 1' / '勋章另一面.2026.S01E01.25fps-QHstudIo.mp4'
        second = root / '勋章另一面.2026.S01E02.25fps.mp4'
        subtitle = second.with_suffix('.chs.ass')
        for file in (first, second, subtitle):
            file.write_bytes(b'test')
        home = SimpleNamespace(suffix_edit=SimpleNamespace(text=lambda: '-SQFY'), win=SimpleNamespace(config={}))
        target = self.root / '勋章另一面 (2026) {tmdb-341510}'
        plan = []
        for ep, video in enumerate((first, second), 1):
            parsed = dict(type='episode', season=1, episode=ep, year=2026,
                          release_group='QHstudIo' if ep == 1 else '')
            renamer.use_archive_id(video, parsed)
            item = dict(old=str(video), title_cn='勋章另一面', parsed=parsed,
                        probed={'video_codec_raw': 'hevc'}, subs=[{'old': str(p)} for p in renamer.find_subtitles(video)])
            HomeInterface._rerender_item(home, item)
            expected = target / 'Season 1' / f'勋章另一面.2026.S01E{ep:02d}.25fps-SQFY.mp4'
            self.assertEqual(Path(item['new']), expected)
            if ep == 2:
                self.assertEqual(Path(item['subs'][0]['new']), expected.with_suffix('.chs.ass'))
            with patch.object(home.suffix_edit, 'text', return_value=''):
                HomeInterface._rerender_item(home, item)
                self.assertEqual(Path(item['new']), target / 'Season 1' / video.name)
            HomeInterface._rerender_item(home, item)
            plan.append(item)
        self.assertTrue(root.exists())
        self.assertFalse(target.exists())
        self.assertEqual(self.apply(plan[:1])['changed'], 0)
        self.assertTrue(first.is_file())
        self.assertTrue(second.is_file())
        self.assertEqual(self.apply(plan)['failed'], 0)
        self.assertFalse(root.exists())
        self.assertEqual(len(list((target / 'Season 1').iterdir())), 3)
        # The GUI still shows the original directory, which was renamed and no longer exists.
        counts = []
        undo_home = SimpleNamespace(folder_edit=SimpleNamespace(text=lambda: str(root)),
                                    selected_files=[], win=SimpleNamespace(config={'log_path': str(self.history)}),
                                    _run_file_action=lambda _, callback, path, **kw: counts.append(callback(path, self.report, **kw)))
        with patch('renamer_clone.QFileDialog.getExistingDirectory', side_effect=AssertionError('unexpected folder picker')):
            HomeInterface._on_undo(undo_home)
        self.assertEqual(len(counts), 1)
        self.assertEqual((counts[0]['failed'], counts[0]['skipped'], counts[0]['changed']), (0, 0, 4))
        self.assertFalse(target.exists())
        self.assertTrue(all(p.is_file() for p in (first, second, subtitle)))

    def test_history_classification_and_legacy_rows(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from renamer_clone import QApplication, HistoryInterface

        app = QApplication.instance() or QApplication([])
        plan = self.plan('a', 'b', subs=True) + self.plan('c', 'd')
        plan[0]['parsed'] = {'matched_type': 'tv'}
        plan[1]['parsed'] = {'type': 'movie'}
        self.history.parent.mkdir()
        self.history.write_text(json.dumps({'entries': [
            {'old': 'legacy.S02E01.mkv', 'new': 'legacy2.mkv'},
            {'old': 'ambiguous.mkv', 'new': 'ambiguous2.mkv'},
        ]}))
        self.assertEqual(self.apply(plan)['changed'], 3)
        batches = renamer.read_history(self.history)
        self.assertEqual([entry['media_type'] for entry in batches[-1]['entries']], ['tv', 'tv', 'movie'])
        history = HistoryInterface(SimpleNamespace(config={'log_path': str(self.history)}))
        first, second = history.row_batches
        self.assertEqual(history.table.item(first, 2).text(), '混合')
        self.assertEqual(history.table.item(first, 3).text(), '3')
        self.assertEqual(history.table.item(second, 2).text(), '混合')
        self.assertEqual(history.table.rowCount(), 4)
        self.assertEqual(history.table.item(second - 1, 0).text(), '日期未知')

    def test_explicit_probe_paths(self):
        ff = self.root / 'ffprobe custom.exe'
        mi = self.root / 'MediaInfo CLI.exe'
        ff.touch()
        mi.touch()
        with patch.object(renamer.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='{}')) as run:
            self.assertEqual(renamer._run_ffprobe('sample.mkv', ff), {})
            self.assertEqual(run.call_args.args[0][0], str(ff.resolve()))
        payload = {'media': {'track': [{'@type': 'Video', 'Width': '1920', 'Height': '1080',
                                       'Format': 'HEVC', 'BitDepth': '10', 'FrameRate': '24.000'}]}}
        result = SimpleNamespace(stdout=json.dumps(payload), check_returncode=lambda: None)
        with patch.object(renamer.subprocess, 'run', return_value=result) as run:
            self.assertEqual(renamer.probe_any('sample.mkv', 'mediainfo', mi)['resolution'], '1080p')
            self.assertEqual(run.call_args.args[0][:2], [str(mi.resolve()), '--Output=JSON'])
            result.stdout = ''
            with self.assertRaisesRegex(RuntimeError, 'CLI'):
                renamer.probe_any('sample.mkv', 'mediainfo', mi, ff)
        with patch('pymediainfo.MediaInfo.parse', return_value=SimpleNamespace(tracks=[])) as parse:
            dll = str(self.root / 'MediaInfo.dll')
            with self.assertRaisesRegex(RuntimeError, 'no video'):
                renamer.probe_any('sample.mkv', 'mediainfo', dll)
            parse.assert_called_once_with('sample.mkv', library_file=dll)

    def test_settings_validation_and_controls(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from renamer_clone import QApplication, Config, SettingsInterface

        app = QApplication.instance() or QApplication([])
        with patch.object(Config, 'PATH', self.root / 'settings.json'):
            cfg = Config()
            notifications, logs = [], []
            win = SimpleNamespace(config=cfg, notify=lambda *args: notifications.append(args),
                                  _apply_theme=lambda: None, log=lambda *args: logs.append(args))
            rules = self.root / 'my-rules.txt'
            options = self.root / 'my-options.yaml'
            rules.touch()
            options.write_text('{}', encoding='utf-8')
            cfg.data.update(rules_path=str(rules), options_path=str(options))
            settings = SettingsInterface(win)
            self.assertTrue(settings.advanced_panel.isHidden())
            settings.advanced_toggle.click()
            self.assertFalse(settings.advanced_panel.isHidden())
            self.assertEqual(settings.rules_edit.text(), str(rules))
            self.assertEqual(settings.options_edit.text(), str(options))
            settings.advanced_toggle.click()
            self.assertTrue(settings.advanced_panel.isHidden())
            self.assertFalse(settings.proxy_host.isEnabled())
            settings.proxy_switch.setChecked(True)
            self.assertTrue(settings.proxy_host.isEnabled())
            self.assertFalse(settings.cache_hours.isEnabled())
            settings.cache_switch.setChecked(True)
            self.assertTrue(settings.cache_hours.isEnabled())
            self.assertTrue(settings.ffprobe_browse.isEnabled())
            self.assertFalse(settings.mediainfo_browse.isEnabled())
            ff = self.root / 'ffprobe.exe'
            mi = self.root / 'MediaInfo.exe'
            ff.touch()
            mi.touch()
            with patch('renamer_clone.QFileDialog.getOpenFileName', return_value=(str(ff), '')):
                settings.ffprobe_browse.click()
            settings.engine_combo.setCurrentText('mediainfo')
            self.assertTrue(settings.mediainfo_path.isEnabled())
            self.assertFalse(settings.ffprobe_browse.isEnabled())
            with patch('renamer_clone.QFileDialog.getOpenFileName', return_value=(str(mi), '')):
                settings.mediainfo_browse.click()
            settings.cache_hours.setText('bad')
            settings.save_btn.click()
            self.assertEqual(notifications[-1][0], 'error')
            self.assertFalse(cfg.PATH.exists())
            settings.cache_hours.setText('48')
            movie_file, movie_folder, file_tags, folder_tags = settings.naming_editors['movie']
            tv_file, tv_folder, *_ = settings.naming_editors['tv']
            self.assertEqual(movie_file.text(), cfg.get('template'))
            self.assertEqual(tv_file.text(), cfg.get('template'))
            self.assertEqual(folder_tags.findData('ext'), -1)
            self.assertGreater(file_tags.findData('production_country'), 0)
            self.assertEqual(file_tags.findData('season_episode'), -1)
            movie_file.setText('{Title_CN}{ext}')
            movie_file.setCursorPosition(len('{Title_CN}'))
            file_tags.setCurrentIndex(file_tags.findData('Year'))
            self.assertEqual(movie_file.text(), '{Title_CN}{Year}{ext}')
            self.assertEqual(movie_file.text(), '{Title_CN}{Year}{ext}')
            self.assertEqual(tv_file.text(), renamer.FILE_TPL)
            self.assertIn('Season 1', settings.naming_previews['tv'].text())
            self.assertNotIn('Season', settings.naming_previews['movie'].text())
            self.assertIn('盗梦空间2010.mkv', settings.naming_previews['movie'].text())
            movie_folder.setText('{title} 电影')
            settings.naming_reset_buttons['movie'].click()
            self.assertEqual(movie_file.text(), renamer.FILE_TPL)
            self.assertEqual(movie_folder.text(), renamer.DEFAULT_FOLDER_TEMPLATE)
            self.assertEqual(tv_file.text(), renamer.FILE_TPL)
            self.assertEqual(settings.season_template_edit.text(), 'Season {season}')
            movie_file.setText('{Title_CN}{Year}{ext}')
            tv_file.setText('{bad_tag}')
            tv_folder.setText('剧集 {title}')
            self.assertIn('模板无效', settings.naming_previews['tv'].text())
            settings.naming_reset_buttons['tv'].click()
            self.assertEqual(tv_file.text(), renamer.FILE_TPL)
            self.assertEqual(tv_folder.text(), renamer.DEFAULT_FOLDER_TEMPLATE)
            self.assertEqual(settings.season_template_edit.text(), 'Season {season}')
            self.assertIn('Season 1', settings.naming_previews['tv'].text())
            self.assertEqual(movie_file.text(), '{Title_CN}{Year}{ext}')
            self.assertFalse(cfg.PATH.exists())
            settings.save_btn.click()
            self.assertEqual(notifications[-1][0], 'success')
            self.assertEqual(Config().get('tmdb_cache_hours'), 48)
            self.assertEqual(Config().get('movie_file_template'), '{Title_CN}{Year}{ext}')
            self.assertEqual(Config().get('tv_file_template'), renamer.FILE_TPL)
            self.assertEqual(Config().get('ffprobe_path'), str(ff))
            self.assertEqual(Config().get('mediainfo_path'), str(mi))
            self.assertEqual(Config().get('rules_path'), str(rules))
            self.assertEqual(Config().get('options_path'), str(options))
            self.assertEqual(len(logs), 1)
            self.assertIn('电影文件名模板', logs[0][0])
            self.assertIn('媒体分析引擎', logs[0][0])
            settings.save_btn.click()
            self.assertEqual(len(logs), 1)
            with patch.object(cfg, 'save', return_value=False):
                movie_file.setText('{Title_EN}{ext}')
                settings.save_btn.click()
            self.assertEqual(logs[-1], ('保存设置失败：无法写入配置文件', 'ERROR'))
            self.assertEqual(cfg.get('movie_file_template'), '{Title_CN}{Year}{ext}')

    def test_batch_table_selection_color_before_mouse_release(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from renamer_clone import QApplication, BatchTable, QTableWidgetItem, Theme, qconfig, setTheme

        app = QApplication.instance() or QApplication([])
        theme = qconfig.get(qconfig.themeMode)
        table = BatchTable(None)
        table.setSelectionBehavior(table.SelectionBehavior.SelectRows)
        table.setColumnCount(3)
        table.setRowCount(2)
        for row in range(2):
            for col in range(3):
                table.setItem(row, col, QTableWidgetItem('Item'))
        table.resize(420, 160)
        table.show()
        try:
            for mode, expected in ((Theme.LIGHT, '#eff5ff'), (Theme.DARK, '#1b2338')):
                with self.subTest(theme=mode):
                    setTheme(mode)
                    table.clearSelection()
                    app.processEvents()
                    table.activateWindow()
                    table.setFocus()
                    app.processEvents()
                    rect = table.visualItemRect(table.item(1, 1))
                    view = table.viewport()
                    QTest.mousePress(view, Qt.LeftButton, pos=rect.center())
                    try:
                        QTest.qWait(180)
                        self.assertIn(1, table.delegate.selectedRows)
                        shot = view.grab()
                        pos = rect.topRight() * shot.devicePixelRatio()
                        self.assertEqual(shot.toImage().pixelColor(pos.x() - 15, pos.y() + 7).name(), expected)
                    finally:
                        QTest.mouseRelease(view, Qt.LeftButton, pos=rect.center())
                    shot = view.grab()
                    self.assertEqual(shot.toImage().pixelColor(pos.x() - 15, pos.y() + 7).name(), expected)
                    self.assertTrue(table.hasFocus())
                    styled = shot.toImage()
                    table.clearFocus()
                    app.processEvents()
                    self.assertEqual(view.grab().toImage(), styled, 'Focus must not add a row or cell outline')
        finally:
            table.close()
            setTheme(theme)

    def test_log_details_persist_as_one_record_per_batch(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from renamer_clone import QApplication, HomeInterface, LogInterface, MainWindow, PlainTextEdit

        app = QApplication.instance() or QApplication([])
        win = SimpleNamespace(config={'suffix': '', 'log_path': str(self.history),
                                      'app_log_path': str(self.root / 'app.log')},
                              notify=lambda *_: None, history=SimpleNamespace(refresh=lambda: None))
        win.log = lambda *args, **kwargs: MainWindow.log(win, *args, **kwargs)
        win.log_page = LogInterface(win)
        home = HomeInterface(win)
        home.plan = self.plan('sample-old', 'sample-new', subs=True)
        home.plan[0].update(probed={'video_codec_raw': 'hevc'}, status='matched')
        home._finish_preview(home.plan)
        self.wait_workbench(home)
        home._run_file_action('重命名', renamer.apply_plan, home.plan, self.history)
        self.wait_workbench(home)
        home._run_file_action('撤销', renamer.undo, self.history)
        self.wait_workbench(home)
        page = LogInterface(win)  # Reload from disk, not from the active workbench.
        self.assertEqual(page.events.count(), 3)
        for row, (action, source, target) in enumerate((('预览完成', 'sample-old', 'sample-new'),
                                                        ('重命名结束', 'sample-old', 'sample-new'),
                                                        ('撤销结束', 'sample-new', 'sample-old'))):
            item = page.events.item(row)
            page.events.itemClicked.emit(item)
            from PySide6.QtWidgets import QTextBrowser
            detail = page.events.itemWidget(page.events.item(row + 1)).findChild(QTextBrowser).toPlainText()
            self.assertIn("原路径", detail)
            self.assertIn("目标", detail)
            self.assertIn(action, detail)
            self.assertIn('操作明细', detail)
            self.assertIn(source + '.mkv', detail)
            self.assertIn(target + '.zh.ass', detail)
            self.assertLess(detail.index(source + '.mkv'), detail.index(target + '.mkv'))
            page.events.itemClicked.emit(item)
        self.assertTrue((self.root / 'sample-old.mkv').exists())
        self.assertTrue((self.root / 'sample-old.zh.ass').exists())

    def test_expanded_log_detail_follows_theme(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QTextBrowser
        from renamer_clone import QApplication, LogInterface, Theme, qconfig, setTheme

        app = QApplication.instance() or QApplication([])
        path = self.root / 'app.log'
        path.write_text('[2026-11-29 00:24:53] [INFO] 预览完成：1 个文件\n', encoding='utf-8')
        page = LogInterface(SimpleNamespace(config={'app_log_path': str(path)}))
        theme = qconfig.get(qconfig.themeMode)
        page.resize(900, 620)
        page.show()
        try:
            setTheme(Theme.LIGHT)
            page._toggle_detail(page.events.item(0))
            text = page.events.itemWidget(page.events.item(1)).findChild(QTextBrowser)
            for mode, background, foreground in ((Theme.LIGHT, '#f4f6fa', '#111827'),
                                                  (Theme.DARK, '#101218', '#f3f4f6'),
                                                  (Theme.LIGHT, '#f4f6fa', '#111827')):
                setTheme(mode)
                app.processEvents()
                self.assertEqual(page.events.count(), 2)
                image = text.viewport().grab().toImage()
                self.assertEqual(image.pixelColor(image.width() - 4, image.height() - 4).name(), background)
                self.assertEqual(text.document().begin().begin().fragment().charFormat().foreground().color(), QColor(foreground))
                self.assertIn('此旧日志未保存逐项明细', text.toPlainText())
        finally:
            page.close()
            setTheme(theme)

    def test_gui_history_and_log_filters(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from renamer_clone import QApplication, HistoryInterface, LogInterface, MainWindow

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        app_log = self.root / 'app.log'
        win = SimpleNamespace(config={'log_path': str(self.history), 'app_log_path': str(app_log)})
        self.apply(self.plan('a', 'b', subs=True))
        self.apply(self.plan('c', 'd'))
        history = HistoryInterface(win)
        from renamer_clone import MessageBoxBase, PlainTextEdit, QMessageBox
        self.assertEqual(history.table.rowCount(), 3)
        self.assertEqual(list(history.row_batches), [1, 2])
        self.assertEqual(history.table.item(1, 3).text(), '1')
        self.assertEqual(history.table.item(2, 3).text(), '2')
        self.assertEqual(history.table.columnSpan(0, 0), 5)
        renamer.undo(self.history, self.report)
        history.refresh()
        with patch.object(MessageBoxBase, 'exec', lambda dialog: self.assertEqual(
                dialog.findChild(PlainTextEdit).toPlainText(), '原文件名：c.mkv\n新文件名：d.mkv\n状态：已撤销')):
            history.status_filter.setCurrentText('已撤销')
            self.assertEqual(history.summary.text(), '显示 1 / 2 个批次')
            self.assertEqual(list(history.row_batches), [1])
            with patch.object(MessageBoxBase, 'exec') as open_details:
                history.table.cellDoubleClicked.emit(0, 0)
                open_details.assert_not_called()
            history.search_edit.setText('没有这部片')
            self.assertEqual(history.table.rowCount(), 0)
            self.assertEqual(history.empty.text(), '没有符合条件的记录')
            history.search_edit.setText(history.history_entries[0][1])
            self.assertEqual(list(history.row_batches), [1])
            history.table.cellDoubleClicked.emit(1, 1)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            history.hide_action.trigger()
        self.assertEqual(history.table.rowCount(), 0)
        self.assertEqual(len(renamer.read_history(self.history)), 2)
        self.assertEqual(renamer.undo(self.history, self.report)['changed'], 2)
        MainWindow.log(win, 'failed?api_key=example&x=1\n  traceback detail', 'ERROR', refresh=False)
        MainWindow.log(win, 'unrelated', 'INFO', refresh=False)
        logs = LogInterface(win)
        logs.level_tabs['错误'][1].click()
        self.assertEqual(logs.level_combo.currentText(), 'ERROR')
        self.assertEqual(logs.events.count(), 1)
        item = logs.events.item(0)
        logs.events.itemClicked.emit(item)
        self.assertEqual(logs.events.count(), 2)
        panel = logs.events.itemWidget(logs.events.item(1))
        from PySide6.QtWidgets import QTextBrowser
        self.assertIn("traceback detail", panel.findChild(QTextBrowser).toPlainText())
        logs.events.itemClicked.emit(item)
        self.assertEqual(logs.events.count(), 1)
        self.assertIn('traceback detail', logs._raw_text)
        self.assertNotIn('unrelated', logs._raw_text)
        self.assertNotIn('example', app_log.read_text(encoding='utf-8'))
        logs.search_edit.setText('TRACEBACK')
        self.assertIn('traceback detail', logs._raw_text)
        self.assertEqual(logs.summary.text(), '显示 1 / 2 条，1 个错误，0 个警告')
        from renamer_clone import QFileDialog, InfoBar
        with patch.object(InfoBar, 'success'), patch.object(QApplication, 'clipboard') as clipboard:
            logs.copy_btn.click()
            clipboard.return_value.setText.assert_called_once_with(logs._raw_text)
        export = self.root / 'filtered.log'
        with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(export), '')):
            logs.export_btn.click()
        self.assertEqual(export.read_text(encoding='utf-8'), logs._raw_text)
        logs.search_edit.setText('unrelated')
        self.assertEqual(logs._raw_text, '')
        logs.level_combo.setCurrentText('全部')
        self.assertIn('unrelated', logs._raw_text)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.No):
            logs._on_clear()
        self.assertTrue(app_log.read_text(encoding='utf-8'))
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            logs._on_clear()
        self.assertEqual(logs.summary.text(), '共 0 条日志，0 个错误，0 个警告')
        self.assertFalse(logs.export_btn.isEnabled())
        self.assertFalse(logs.copy_btn.isEnabled())
        history.refresh()
        self.assertEqual(history.table.rowCount(), 0)
        self.assertEqual(len(renamer.read_history(self.history)), 2)


    def test_fmt_fps_rounds_to_integer(self):
        self.assertEqual([renamer.fmt_fps(x) for x in (29.97, 23.976, 50.0, 59.94)],
                         ['30fps', '24fps', '50fps', '60fps'])

    def test_season_root_archive_does_not_nest_inside_season(self):
        root = self.root / '视频' / '房屋大救兵'
        season = root / 'Season 1'
        season.mkdir(parents=True)
        video = season / '房屋大救兵.S01E01.mkv'
        video.write_bytes(b'video')
        title, year, tmdbid = '房屋大救兵', 2019, 117139
        repair = {}
        directory = renamer.media_folder(video, title, year, tmdbid, season=1,
            season_template='Season {season}', template='{title}{year_tag}{tmdb_tag}',
            fields={'title': title, 'year': str(year), 'tmdbid': str(tmdbid)}, repair=repair)
        self.assertEqual(directory, self.root / '视频' / '房屋大救兵 (2019) {tmdb-117139}' / 'Season 1')
        self.assertEqual(repair, {'old': str(root), 'new': str(self.root / '视频' / '房屋大救兵 (2019) {tmdb-117139}')})

    def test_existing_sibling_archive_receives_remaining_season(self):
        canonical = self.root / '视频' / '房屋大救兵 (2019) {tmdb-117139}'
        (canonical / 'Season 1').mkdir(parents=True)
        season = self.root / '视频' / '房屋大救兵' / 'Season 2'
        season.mkdir(parents=True)
        video = season / '房屋大救兵.S02E01.mkv'
        video.write_bytes(b'video')
        repair = {}
        directory = renamer.media_folder(video, '房屋大救兵', 2019, 117139, season=2,
            season_template='Season {season}', template='{title}{year_tag}{tmdb_tag}',
            fields={'title': '房屋大救兵', 'year': '2019', 'tmdbid': '117139'}, repair=repair)
        self.assertEqual(directory, canonical / 'Season 2')
        self.assertEqual(repair, {})

    def test_loose_episodes_reuse_existing_archive_without_mkdir(self):
        from renamer_clone import HomeInterface
        show = self.root / "示例剧集"
        season = show / "示例剧集 (2017) {tmdb-123456}" / "Season 1"
        season.mkdir(parents=True)
        first = season / "示例剧集.2017.S01E01.mp4"
        first.write_bytes(b"first")
        files = [show / f"示例剧集.S01E{i:02d}.mp4" for i in range(2, 9)]
        for file in files:
            file.write_bytes(file.name.encode())
        with patch.object(renamer, "probe_any", return_value={"video_codec_raw": "avc"}):
            plan = renamer.plan_renames(show, files=files)
        home = SimpleNamespace(win=SimpleNamespace(config={"season_template": "Season {season}"}),
                               suffix_edit=SimpleNamespace(text=lambda: "GROUP"))
        for item in plan:
            HomeInterface._rerender_item(home, item)
            self.assertEqual(Path(item["new"]).parent, season)
            self.assertIn(".2017.", Path(item["new"]).name)
        real_mkdir = Path.mkdir
        def guarded_mkdir(path, *args, **kwargs):
            if path.is_relative_to(show):
                raise PermissionError("mount forbids mkdir")
            return real_mkdir(path, *args, **kwargs)
        with patch.object(Path, "mkdir", guarded_mkdir):
            self.assertEqual(self.apply(plan)["changed"], 7)
        self.assertEqual(renamer.undo(self.history, self.report)["changed"], 7)
        self.assertEqual(first.read_bytes(), b"first")
        for file in files:
            self.assertEqual(file.read_bytes(), file.name.encode())
        (show / "示例剧集 (2020) {tmdb-123}" / "Season 1").mkdir(parents=True)
        parsed = renamer.parse_one(files[0].name, [], {})
        renamer._use_existing_show(files[0], parsed, {})
        self.assertNotIn("archive_tmdbid", parsed)

    def test_source_evidence_and_manual_override(self):
        path = self.root / "示例电影.2015.GER.1080p.WEB-DL.mkv"
        parsed = renamer.parse_one(path.name, [], {})
        video = {"bluray_video": True, "resolution": "1080p", "video_codec_raw": "avc"}
        renamer.apply_source(parsed, video, path)
        fields = renamer.build_fields(parsed, video, "示例电影")
        self.assertIn(".GER.1080p.BluRay.REMUX.", renamer.render(renamer.FILE_TPL, fields))
        parsed["source_override"] = "WEBRip"
        renamer.apply_source(parsed, video, path)
        self.assertEqual((parsed["source"], parsed["release_type"]), ("WEBRip", ""))
        parsed.pop("source_override")
        renamer.apply_source(parsed, video, path)
        self.assertEqual(parsed["release_type"], "REMUX")
        video["resolution"] = "2160p"
        self.assertEqual(renamer.resolve_source({}, video, "video.mkv")[0], "Ultra HD BluRay REMUX")
        self.assertFalse(renamer.resolve_source({}, {"width": 3840}, "video.mkv")[0])
        self.assertFalse(renamer.resolve_source({}, {"video_encoder": "x264"}, "S01E02.mp4")[0])
        for tag in ("BluRay", "WEB-DL", "WEBRip", "BDRip", "UHD", "Ultra HD BluRay"):
            with self.subTest(tag=tag):
                self.assertEqual(renamer.resolve_source({}, {"source_titles": ["Film." + tag]}, "video.mkv")[0], tag)
                self.assertEqual(renamer.resolve_source({}, {}, Path(tag) / "Season 1" / "S01E02.mp4")[0], tag)

    def test_cloud_combined_rename_fallback_and_undo(self):
        plan = self.plan("source", "changed", subs=True)
        plan[0]["wrap_folder"] = True
        for row in [plan[0], *plan[0]["subs"]]:
            row["new"] = str(self.root / "Season 1" / Path(row["new"]).name)
        rename = Path.rename
        def mount_move(path, target):
            if path.parent != target.parent and path.name != target.name:
                err = OSError("combined operation unsupported")
                err.winerror = 50
                raise err
            return rename(path, target)
        with patch.object(Path, "rename", mount_move):
            self.assertEqual(self.apply(plan)["changed"], 2)
            self.assertEqual(renamer.undo(self.history, self.report)["changed"], 2)
        self.assertEqual((self.root / "source.mkv").read_bytes(), b"payload")
        self.assertTrue((self.root / "source.zh.ass").exists())

    def test_cloud_rename_rolls_back_and_preserves_conflict(self):
        plan = self.plan("a", "b")
        plan[0].update(wrap_folder=True, new=str(self.root / "Season 1" / "b.mkv"))
        rename = Path.rename
        def no_move(path, target):
            if path.parent != target.parent:
                err = OSError("move denied")
                err.winerror = 50
                raise err
            return rename(path, target)
        with patch.object(Path, "rename", no_move):
            self.assertEqual(self.apply(plan)["failed"], 1)
            self.assertFalse((self.root / "b.mkv").exists())
            (self.root / "b.mkv").write_bytes(b"keep")
            self.assertEqual(self.apply(plan)["failed"], 1)
        self.assertEqual((self.root / "a.mkv").read_bytes(), b"payload")
        self.assertEqual((self.root / "b.mkv").read_bytes(), b"keep")

    def test_region_in_release_position_and_template_upgrade(self):
        from renamer_clone import Config
        path = self.root / "settings.json"
        previous = renamer.FILE_TPL.replace(".{region}", "")
        path.write_text(json.dumps(dict(movie_file_template=previous, release_template_migrated=True)))
        with patch.object(Config, "PATH", path):
            template = Config().get("movie_file_template")
        for name, expected in [("示例电影.2015.GER.1080p.BluRay.Remux.mkv", "GER"),
                               ("示例电影.2015.GER.1080p.WEB-DL.mkv", "GER"),
                               ("示例电影.2015.1080p.BluRay.DTS-GER.mkv", "")]:
            parsed = renamer.parse_one(name, *renamer.load_recognition())
            self.assertEqual(parsed["region"], expected)
            fields = renamer.build_fields(parsed, dict(video_codec_raw="avc", resolution="1080p"), "示例电影")
            result = renamer.render_filename(template, fields, ".mkv")
            self.assertEqual(result.count(".GER."), int(bool(expected)))
            self.assertNotIn("..", result)

    def test_preview_cache_invalidates_on_change_and_keeps_track_choices_separate(self):
        video = self.root / "sample.mkv"
        video.write_bytes(b"1")
        info = renamer._audio_fields([renamer._ff_audio(dict(codec_name=c, channels=2))
                                      for c in ("aac", "flac")], "ffprobe")
        info.update(video_codec_raw="avc")
        def preview(policy):
            return renamer.plan_renames(self.root, cache_probes=True, audio_policy=policy)[0]["probed"]
        with patch.object(renamer, "probe_any", return_value=info) as probe:
            self.assertEqual(preview("第一条音轨")["audio_codec_raw"], "aac")
            self.assertEqual(preview("最高音质优先")["audio_codec_raw"], "flac")
            self.assertEqual(probe.call_count, 1)
            video.write_bytes(b"12")
            preview("最高音质优先")
            self.assertEqual(probe.call_count, 2)

    def test_quick_mkv_retries_ambiguous_dts(self):
        video = self.root / "sample.mkv"
        video.touch()
        v = SimpleNamespace(track_type="Video", width=1920, height=1080, frame_rate=24,
                            format="AVC", bit_depth=8, bit_rate=12000000)
        def tracks(profile):
            audio = SimpleNamespace(track_type="Audio", format="DTS", channel_s=6, commercial_name=profile)
            return SimpleNamespace(tracks=[v, audio])
        with patch("pymediainfo.MediaInfo.parse", side_effect=[tracks("DTS"), tracks("DTS-HD Master Audio")]) as parse:
            data = renamer.probe_any(str(video), "mediainfo", "test.dll", quick=True)
            self.assertEqual(parse.call_count, 2)
            self.assertEqual(renamer.build_fields({}, data, "")["audioCodec"], "DTS-HD MA 5.1")

    def test_legacy_template_keeps_remux_in_preview(self):
        from renamer_clone import Config, HomeInterface
        legacy = renamer.FILE_TPL.replace(".{release_type}", "").replace(".{region}", "")
        path = self.root / "legacy.json"
        custom = "{title}{fileExt}"
        path.write_text(json.dumps(dict(template=legacy, movie_file_template=legacy,
                                        tv_file_template=custom)), encoding="utf8")
        with patch.object(Config, "PATH", path):
            cfg = Config()
            self.assertEqual(cfg.get("tv_file_template"), custom)
            self.assertEqual(cfg.get("template"), renamer.FILE_TPL)
            for name in ("示例电影.2015.1080p.BluRay.mkv", "示例影片.2003.1080p.Bluray.Remux.SDR.mkv"):
                parsed = renamer.parse_one(name, *renamer.load_recognition())
                probed = dict(resolution="1080p", video_bitrate=12653374, bluray_video=True, video_codec_raw="h264",
                              audio_codec_raw="dts", audio_profile="XLL")
                if "Remux" in name:
                    probed["video_encoder"] = "x264"
                item = dict(old=str(self.root / name), parsed=parsed, probed=probed, title_cn=parsed["title"])
                home = SimpleNamespace(plan=[item], win=SimpleNamespace(config=cfg),
                                       suffix_edit=SimpleNamespace(text=lambda: "GROUP"))
                home._rerender_item = lambda it: HomeInterface._rerender_item(home, it)
                renamer.apply_source(item["parsed"], item["probed"], item["old"])
                home._rerender_item(item)
                self.assertEqual(Path(item["new"]).name.count(".BluRay.REMUX."), 1)
            self.assertEqual(renamer.infer_blu_ray(probed), "BluRay")
            cfg.set("movie_file_template", legacy)
            self.assertEqual(Config().get("movie_file_template"), legacy)

    def test_bluray_release_type_and_probe_remux_inference(self):
        from renamer_clone import HomeInterface
        self.assertEqual(renamer.fmt_resource_type('Ultra HD Blu-ray'), 'Ultra HD BluRay')
        self.assertEqual(renamer.fmt_resource_type('Blu-ray'), 'BluRay')
        self.assertEqual(renamer.infer_blu_ray({'audio_codec_raw': 'dts', 'audio_profile': 'MA / Core',
            'resolution': '2160p', 'video_bitrate': 60000000}), 'REMUX')
        item = {'parsed': {'source': 'Blu-ray', 'release_type': ''},
                'probed': {'audio_codec_raw': 'dts', 'audio_profile': 'MA / Core',
                           'resolution': '1080p', 'video_bitrate': 30000000}}
        renamer.apply_source(item["parsed"], item["probed"], "Film.BluRay.mkv")
        self.assertEqual(item['parsed']['release_type'], 'REMUX')
        self.assertEqual(item['parsed']['source'], 'Blu-ray')

class AudioTests(unittest.TestCase):
    def test_formats(self):
        for raw, profile, expected in [
            ("DTS", "XLL", "DTS-HD MA 5.1"), ("DTS", "XBR", "DTS-HD HRA 5.1"),
            ("DTS", "DTS-HD Master Audio", "DTS-HD MA 5.1"), ("DTS", "", "DTS 5.1"),
            ("DTS", "DTS-HD MA + DTS:X", "DTS-X 5.1"), ("MLP FBA", "", "TrueHD 5.1"),
            ("MLP FBA", "Dolby TrueHD with Dolby Atmos", "TrueHD 5.1 Atmos"),
            ("E-AC-3", "JOC", "DDP 5.1 Atmos"), ("pcm_s24le", "", "LPCM 5.1")
        ]:
            with self.subTest(raw=raw, profile=profile):
                self.assertEqual(renamer.fmt_audio_codec(raw, profile, "5.1"), expected)

    def test_mediainfo_tracks(self):
        tracks = [SimpleNamespace(track_type="Video", width=1920, height=1080, format="AVC",
                                  bit_rate=30000000, frame_rate=24)]
        for codec, commercial, language, default, title in [
            ("MLP FBA", "Dolby TrueHD", "en", "No", "Commentary"),
            ("AC-3", "", "zh", "Yes", ""),
            ("DTS", "DTS-HD Master Audio", "en", "No", "")
        ]:
            tracks.append(SimpleNamespace(track_type="Audio", format=codec, commercial_name=commercial,
                                          language=language, default=default, title=title, channel_s=6))
        data = renamer._normalize_mediainfo(tracks)
        self.assertEqual(renamer.build_fields({}, data, "")["audioCodec"], "DTS-HD MA 5.1")
        self.assertEqual(renamer.infer_blu_ray(data), "REMUX")
        self.assertIn("已选", list(renamer.audio_details(data))[2])
        for policy, index in zip(renamer.AUDIO_POLICIES, [2, 1, 0, 1]):
            renamer._select_audio(data, policy, "chi")
            self.assertEqual(data["audio_index"], index)


if __name__ == '__main__':
    unittest.main()
