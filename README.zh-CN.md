# Z7 Color Lab

[English](README.md) | 简体中文

在 Mac 上给 Nikon Z7 的 NEF 照片套**尼康云创（灵活颜色）滤镜**并批量导出，用来替代 Lightroom 的调色部分。

**[官网](https://max-bin.github.io/z7-color-lab/zh/)**，**[下载 Mac 版](https://github.com/Max-Bin/z7-color-lab/releases/latest)**

![Z7 Color Lab 正在对比原图和滤镜效果](docs/images/app-zh.webp)

初代 Z7 机身不支持灵活颜色，但尼康工坊（NX Studio）可以在电脑上把它套到 Z7 的 NEF 上。
这个工具只借用尼康工坊的显影引擎，界面和批量导出是自己的，所以颜色是尼康的，操作不必忍受尼康工坊。

## 特点

- **点滤镜马上看到效果。** 每款滤镜先用自制的全色域色卡测一次，得到一张颜色表，之后换任何照片都是即时预览；停下后自动换成尼康引擎的准确图。
- **颜色可信。** 与尼康工坊手动导出相比，平均 ΔE2000 为 0.04。导出始终使用尼康引擎。
- **用照片仿色。** 放进 1–10 张喜欢的照片，格式不限（JPEG、PNG、HEIC、WebP、AVIF、TIFF、RAW），就能得到一款风格接近的 NP3。也可以放进自己在 Lightroom 里修好的成片：每张都和对应的 NEF 逐点比较，裁切、转正过也没关系，仿得很接近。
- **把滤镜带进 Lightroom。** 任何一款灵活颜色滤镜都能存成 Lightroom / Camera Raw 配置文件。里面是一张颜色表，所以和尼康自己的颜色非常接近（用一张真实的 Z7 照片测了五款，ΔE2000 为 0.2–0.8）。也可以存成普通预设，滑块能继续调，但没那么准。
- **把 Lightroom 预设带进来。** 导入 `.xmp`、`.lrtemplate`、`.dng` 预设，得到 NP3 滤镜。每个滑块、曲线、混色器和颜色分级的效果都用 Adobe Camera Raw 实测过；拿 30 款没参与测量的 Adobe 自带预设检验，算出来的颜色平均只差 ΔE2000 1.0。NP3 能做的事比预设少，所以最后的滤镜会偏得多一些：拿其中九款在真实照片上测，平均差 2.6，不套滤镜时差 6.2。色调很重的黑白预设会丢掉一部分色调（测的那一款差 7.7）。白平衡、相机配置文件、蒙版、颗粒和暗角带不过来，应用会逐个列出每款预设少了什么。
- **按风格找滤镜。** 可以只看黑白、偏暖、偏冷、浓郁、清淡、高反差、低反差或黑位泛灰的滤镜，也可以列出和某款最相似的滤镜。依据是实测的颜色，不是名字。
- **亮度可以和 Lightroom 一致。** 开了动态 D-Lighting 拍的照片，尼康引擎会明显提亮，Lightroom 则不理会这个设置。关掉 D-Lighting，就按没开它来显影。
- **管理自己的滤镜。** 可以改名、移到废纸篓、存成文件，也可以连同收藏一起备份成一个 ZIP，以后再导入回来。
- **强度可调**，拖动时实时变化。
- **批量导出** JPEG 或 16 位 TIFF，带 sRGB 描述文件和拍摄信息；可暂停、重试，中途崩溃后能接着导，不漏不重。导出期间 Mac 不会自动睡眠。
- **支持简体中文和英文**，默认跟随系统语言，随时可以切换。
- **附带 2030 款滤镜**，可搜索、收藏、导入自己的 NP3。其中 1702 款能在电脑上套用，328 款旧格式供机内使用；1247 款由程序按胶片参数生成，未经实测。
- **照片不上传，NEF 只读，不覆盖已有文件。**

## 需要

- 装有 macOS 13 或更高版本、能运行尼康工坊的 Mac。在 Apple 芯片上开发；Intel 版只在 Rosetta 转译下测试过
- [尼康工坊 NX Studio](https://downloadcenter.nikonimglib.com/)，安装并登录过一次；开发时使用 1.11.0

## 安装

1. 安装尼康工坊，打开并登录一次。
2. 下载最新版：[Apple 芯片](https://github.com/Max-Bin/z7-color-lab/releases/latest/download/Z7-Color-Lab-Apple-silicon.dmg)或 [Intel 芯片](https://github.com/Max-Bin/z7-color-lab/releases/latest/download/Z7-Color-Lab-Intel.dmg)。打开后把 Z7 Color Lab 拖进“应用程序”。
3. 打开 Z7 Color Lab。它已经过苹果签名和公证；第一次打开时，macOS 会问是否打开从网上下载的应用，点**打开**。

应用里附带两张 CC0 样片，在开始页面点**试用样片**就能打开。

### 从源代码运行

需要 [uv](https://docs.astral.sh/uv/)（`brew install uv`），它会自动准备合适的 Python。界面会在 Chrome 或 Edge 里打开。

```sh
git clone https://github.com/Max-Bin/z7-color-lab.git
cd z7-color-lab
uv venv --python 3.13
uv pip install -e .
.venv/bin/python launcher.py
```

想自己打包应用和 DMG，先运行一次 `scripts/build_looks.py`，再运行 `scripts/make_dmg.sh`。需要 Xcode 命令行工具。

## 快捷键

| 键 | 作用 |
|---|---|
| ← → | 上一张、下一张照片 |
| ↑ ↓ | 上一款、下一款滤镜 |
| 空格（按住） | 看原图 |
| ⌘A | 全选照片 |
| ⌘R | 重新载入文件夹，比如又拷入了新照片时 |
| F | 收藏当前滤镜 |
| Shift + 勾选 | 连续选中多张照片 |

## 已知限制

- 调用尼康工坊的引擎**不是尼康公开的功能**，尼康工坊升级后可能失效。
- 只在初代 Z7（固件 3.80）的照片上系统测试过。
- 即时预览是近似的：在 4 张没参与计算的照片上平均 ΔE2000 约 0.6–1.6；机内设置差别大的照片会偏到 3 左右。准确图和导出不受影响。
- 用喜欢的照片仿色，结果是风格接近，不会一模一样，因为没有它们的原片。在 40 次隐藏滤镜的盲测里，用 4 张样张，其他照片上的平均 ΔE2000 从 9.3 降到 5.4，用 10 张降到 4.7；只有 1 张时只能算大致参考。
- 用自己修好的照片仿色，无法还原蒙版、修图等优化校准本身没有的功能。用真实的 Lightroom 成片测试，只看没参与仿色的照片：Lightroom 默认的 Adobe Color，ΔE2000 从 8–10 降到约 1.3（一张夜景是 3.7）；用了去雾和清晰度的重度调色，从约 19 降到 3–4，但 5 张里有 2 张在 9 左右，因为这两个工具会随每张照片的内容变化。
- 导出的 Lightroom 配置文件，是按 Z7 的色卡换算、再用 Z7 照片检验的；别的机型可能偏得稍多一点。
- 导出的 Lightroom 预设，滑块数值是按实测数据算出来的：同样那五款差 ΔE2000 0.4–2.0，还没有用 Lightroom 实际渲染核对过。
- 导出全尺寸照片约 3–6 秒一张，取决于电脑负载。

## 代码

| 文件 | 作用 |
|---|---|
| `nikon_engine.py` | 调用尼康引擎 |
| `chart.py`、`looks.py` | 生成色卡 NEF，测出每款滤镜的颜色表 |
| `matching.py`、`match_desk.py` | 用照片仿色 |
| `align.py` | 找出裁切或转过的成片在原片里的位置 |
| `recipe.py`、`response.py`、`solve.py` | 写 NP3、预测每个参数的作用、搜索参数 |
| `camera_raw.py`、`profile.py` | Lightroom 滑块的实测效果；把滤镜写成 Lightroom 配置文件 |
| `traits.py` | 判断滤镜的风格，找相似的滤镜 |
| `style.py` | 估计没有原片的照片是什么风格 |
| `previews.py` | 引擎排队和预览缓存 |
| `develop.py`、`export_queue.py` | 成片和批量导出 |
| `library.py` | 滤镜库 |
| `studio.py`、`studio_web/` | 本地界面，只在本机可访问 |
| `studio_web/languages/` | 各语言的译文；复制 `zh.json` 即可添加新语言 |
| `mac/` | 原生 Mac 窗口、图标和 DMG |

运行测试：`.venv/bin/python -m unittest discover -s tests`

设置和导出记录在 `~/Library/Application Support/Z7ColorLab`，预览缓存在 `~/Library/Caches/Z7ColorLab`（上限 1 GB）。

## 许可和致谢

代码以 [MIT](LICENSE) 发布，基于 [Z5 Color Lab](https://github.com/FrogINcharge/Z5-Color-Lab)，并参考了
[nikon-picture-control-matcher](https://github.com/gerard662/nikon-picture-control-matcher) 和 [picture-control-buddy](https://github.com/good-news-everyone/picture-control-buddy)，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

**`filters/` 里的滤镜不在 MIT 范围内**，版权归尼康和各原作者，来源与许可逐一列在 [filters/LICENSES.zh-CN.md](filters/LICENSES.zh-CN.md)。
作者如需更正署名或移除，请提交 issue。

本项目与尼康公司无关，也未获其认可。Nikon、NX Studio、Picture Control 等名称归尼康公司所有。
