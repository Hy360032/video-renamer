# 片鉴 · 影视重命名助手

Windows 单文件版：[GitHub Releases](https://github.com/Hy360032/video-renamer/releases/latest)

影视视频重命名工具：读取文件名规则 + guessit + ffprobe/MediaInfo + TMDB 中文名，按 Symedia 风格模板批量重命名，并联动同 stem 字幕。

## 功能
- 规则预处理（my-symedia-rule/custom_words.txt 左式正则 => 右式，支持锁定与偏移捕获）
- guessit 解析 + 中文季集兜底
- ffprobe / MediaInfo 双引擎元数据分析
- TMDB v3 API Key 补中文名、搜索/批量搜索、TMDB 缓存
- 蓝光/REMUX 推断（无损音频 + 码率）
- Fluent UI（PySide6 + PySide6-Fluent-Widgets）：影视工作台、批次历史、运行日志、设置、关于，支持浅色和深色主题
- 预览 / 执行重命名 / JSON 日志撤销 / 字幕联动
- 崩溃保护（faulthandler + crash.log）

## 依赖
```text
requests
guessit==3.8.0
PyYAML
PySide6
PySide6-Fluent-Widgets
pymediainfo
```

## 运行
```powershell
pip install -r requirements.txt
$env:TMDB_API="你的TMDB v3 api key"
python renamer_clone.py
```

## 打包 exe
```powershell
python -m pip install "pyinstaller>=6.22,<7"
python build_windows.py D:/Downloads/片鉴.exe
```

脚本只收集运行所需的依赖和资源，保留图标及 MediaInfo 库，不覆盖现有 EXE。

## 说明
- 默认使用 GuessIt 自带规则和中文季集兜底，不读取外部识别文件。需要时在「设置 → 高级设置」选用，也可在命令行传入 `--rules` 和 `--options`。
- TMDB API Key 走 v3 api_key 查询参数；本机直连 TMDB 不通时在设置页开启代理。
- 命名模板与 Symedia 兼容，默认使用中文标题。电影和剧集可各自恢复默认模板，保存设置后生效。
- 运行日志按批次汇总并合并重复异常；改名前后的文件名可在历史记录中双击批次查看。

## 外部依赖
- 仓库保留可选的 `custom_words.txt`（上游：https://github.com/Hy360032/my-symedia-rule）与 `options.yaml`，不需要随 EXE 分发。
- ffprobe 需在 PATH；也可在设置页切换 MediaInfo 引擎
