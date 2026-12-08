# 片鉴 · 影视重命名助手

片鉴是一个 Windows 桌面工具，用于批量识别、重命名和归档电影与电视剧。**先预览改名结果，再动文件**；同名字幕会随视频一起处理。

[下载 Windows 便携版](https://github.com/Hy360032/video-renamer/releases/latest) · [更新记录](CHANGELOG.md) · [可选识别规则](https://github.com/Hy360032/my-symedia-rule)

## 快速上手

1. 到 [GitHub Releases](https://github.com/Hy360032/video-renamer/releases/latest) 下载 `Pianjian-v*-portable.zip`，完整解压后运行目录里的 `Pianjian-v*-portable.exe`。保留同目录的 `_internal`，无需安装 Python。
2. 拖入视频或文件夹，也可以用工作台上的「选择文件」或「选择文件夹」。程序会在后台扫描并生成预览。
3. 核对原文件名、集数和新文件名。双击表格可看完整内容；识别有误时，可修正片名、季数或集数偏移，再预览。
4. 确认后点击「改名并归档」。改名前后的文件名可在「历史记录」里查看；需要恢复时，用工作台上的「撤销」。

## 能做什么

| 功能 | 说明 |
| --- | --- |
| 影视识别 | 用 GuessIt 和中文季集规则解析文件名；可借助 TMDB 匹配影视条目，也可手动确认。 |
| 媒体分析 | 用 ffprobe 或 MediaInfo 读取分辨率、编码、音轨等信息，供命名模板使用。 |
| 批量改名与归档 | 电影、电视剧各用一套文件名和文件夹模板；剧集可使用独立季目录。 |
| 字幕联动 | 改名时同步处理关联的同名字幕。 |
| 历史与日志 | 历史按日期分组，支持片名与状态筛选；运行日志按批次展示，可展开逐文件明细、筛选和导出。 |

## 首次使用时怎么设

- **TMDB**：需要在线匹配时，在「设置」填入 TMDB API Key。未配置时仍可做本地文件名识别。直连 TMDB 不通时，可在设置中配置代理。
- **媒体分析**：默认使用 ffprobe；可从 PATH 查找，也可手动指定路径。Windows 便携版内含 MediaInfo 库，不想单独配置 ffprobe 时，可改用 MediaInfo。
- **命名模板**：默认使用中文片名。电影和电视剧的模板可分别修改、预览或恢复默认，保存后重新预览即可应用。
- **识别规则**：默认不依赖外部规则。需要时，在「设置 → 高级设置」选择 `custom_words.txt` 或 `options.yaml`。

## 从源码运行与打包

在仓库目录运行：

```powershell
python -m pip install -r requirements.txt
python renamer_clone.py
```

打包 Windows 便携目录，输出路径须不存在：

```powershell
python -m pip install "pyinstaller>=6.22,<7"
python build_windows.py --onedir Pianjian-dev-portable
python -m zipfile -c Pianjian-dev-portable.zip Pianjian-dev-portable
```

运行回归用例：`python -m unittest -q`。核心识别与改名逻辑在 [renamer.py](renamer.py)，桌面界面在 [renamer_clone.py](renamer_clone.py)。
