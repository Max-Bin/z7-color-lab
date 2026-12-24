# Z7 Color Lab

在 Mac 上给 Nikon Z7 的 NEF 照片套**尼康云创（灵活颜色）滤镜**并批量导出，用来替代 Lightroom 的调色部分。

*Apply Nikon Imaging Cloud (Flexible Color) recipes to Nikon Z7 NEF photos on a Mac, using NX Studio's own rendering engine behind a cleaner interface. Everything runs locally.*

![界面截图](docs/screenshot.jpg)

初代 Z7 机身不支持灵活颜色，但尼康工坊（NX Studio）可以在电脑上把它套到 Z7 的 NEF 上。
这个工具只借用尼康工坊的显影引擎，界面和批量导出是自己的，所以颜色是尼康的，操作不必忍受尼康工坊。

## 特点

- **点滤镜马上看到效果。** 每款滤镜先用自制的全色域色卡测一次，得到一张颜色表，之后换任何照片都是即时预览；停下后自动换成尼康引擎的准确图。
- **颜色可信。** 与尼康工坊手动导出相比，平均 ΔE2000 为 0.04。导出始终使用尼康引擎。
- **强度可调**，拖动时实时变化。
- **批量导出** JPEG 或 16 位 TIFF，带 sRGB 描述文件和拍摄信息；可暂停、重试，中途崩溃后能接着导，不漏不重。
- **附带 2013 款滤镜**，可搜索、收藏、导入自己的 NP3。其中 1685 款能在电脑上套用，328 款旧格式供机内使用；1247 款由程序按胶片参数生成，未经实测。
- **照片不上传，NEF 只读，不覆盖已有文件。**

## 需要

- macOS（在 Apple 芯片的 Mac 上开发和测试）
- [尼康工坊 NX Studio](https://downloadcenter.nikonimglib.com/)，安装并登录过一次；开发时使用 1.11.0
- [uv](https://docs.astral.sh/uv/)（`brew install uv`），它会自动准备合适的 Python

## 安装

```sh
git clone https://github.com/Max-Bin/z7-color-lab.git
cd z7-color-lab
uv venv --python 3.13
uv pip install -e .
.venv/bin/python launcher.py
```

想双击打开，运行 `scripts/make_app.sh`，会在项目文件夹旁边生成 `Z7 Color Lab.app`。

`samples/` 里有两张 CC0 的测试 NEF，可以直接打开试用。

## 快捷键

| 键 | 作用 |
|---|---|
| ← → | 上一张、下一张照片 |
| ↑ ↓ | 上一款、下一款滤镜 |
| 空格（按住） | 看原图 |
| F | 收藏当前滤镜 |
| Shift + 勾选 | 连续选中多张照片 |

## 已知限制

- 调用尼康工坊的引擎**不是尼康公开的功能**，尼康工坊升级后可能失效。
- 只在初代 Z7（固件 3.80）的照片上系统测试过。
- 即时预览是近似的：在 4 张没参与计算的照片上平均 ΔE2000 约 0.6–1.6；机内设置差别大的照片会偏到 3 左右。准确图和导出不受影响。
- 导出全尺寸照片约 3–6 秒一张，取决于电脑负载。

## 代码

| 文件 | 作用 |
|---|---|
| `nikon_engine.py` | 调用尼康引擎 |
| `chart.py`、`looks.py` | 生成色卡 NEF，测出每款滤镜的颜色表 |
| `previews.py` | 引擎排队和预览缓存 |
| `develop.py`、`export_queue.py` | 成片和批量导出 |
| `library.py` | 滤镜库 |
| `studio.py`、`studio_web/` | 本地界面，只监听 127.0.0.1 |

运行测试：`.venv/bin/python -m unittest discover -s tests`

设置和导出记录在 `~/Library/Application Support/Z7ColorLab`，预览缓存在 `~/Library/Caches/Z7ColorLab`（上限 1 GB）。

## 许可和致谢

代码以 [MIT](LICENSE) 发布，基于 [Z5 Color Lab](https://github.com/FrogINcharge/Z5-Color-Lab)，并参考了
[nikon-picture-control-matcher](https://github.com/gerard662/nikon-picture-control-matcher)，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

**`filters/` 里的滤镜不在 MIT 范围内**，版权归尼康和各原作者，来源与许可逐一列在 [filters/LICENSES.md](filters/LICENSES.md)。
作者如需更正署名或移除，请提交 issue。

本项目与尼康公司无关，也未获其认可。Nikon、NX Studio、Picture Control 等名称归尼康公司所有。
