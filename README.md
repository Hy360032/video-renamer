# video-renamer

影视视频重命名工具：读取文件名规则 + guessit + ffprobe/MediaInfo + TMDB 中文名，按 Symedia 风格模板批量重命名，并联动同 stem 字幕。

## 功能
- 规则预处理（my-symedia-rule/custom_words.txt 左式正则 => 右式，支持锁定与偏移捕获）
- guessit 解析 + 中文季集兜底
- ffprobe / MediaInfo 双引擎元数据分析
- TMDB v3 API Key 补中文名、搜索/批量搜索、TMDB 缓存
- 蓝光/REMUX 推断（无损音频 + 码率）
- Fluent UI（PySide6 + PySide6-Fluent-Widgets）：主页、历史、日志、设置、关于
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
python -m PyInstaller --noconfirm --onefile --noconsole --name RenamerFull `
  --paths . `
  --collect-all guessit --collect-all rebulk --collect-all babelfish `
  --collect-all qfluentwidgets --collect-all qframelesswindow `
  renamer_clone.py
```

## 说明
- 规则文件与 options.yaml 路径在设置页配置。
- TMDB API Key 走 v3 api_key 查询参数；本机直连 TMDB 不通时在设置页开启代理。
- 命名模板与 Symedia 兼容，默认使用中文标题。

## 外部依赖
- custom_words.txt 已包含在本仓库（上游：https://github.com/Hy360032/my-symedia-rule）
- options.yaml 已包含在本仓库，默认使用仓库内相对路径
- ffprobe 需在 PATH；也可在设置页切换 MediaInfo 引擎
