# 照片管理

Windows 本地照片浏览与构图整理工具。主程序位于项目根目录下的 `PhotoManager`。

- **浏览**：选择目录或输入路径，按名称、EXIF 拍摄时间或类型排序，名称和时间可切换升降序。缺失拍摄时间时使用文件修改时间。仅解码可见卡片的缩略图。默认双击打开原始分辨率的预览，可在设置中切换单击或双击，并选择在主窗口内或新窗口打开，支持适应窗口和 100% 像素查看。
- **整理**：确认后用 DINOv3 对全部支持的照片重新分组，成功后替换当前分组和封面。文件夹式和列表视图都显示封面的拍摄时间，缺失时使用文件修改时间。双击进入组。在整理区用 Ctrl 或 Shift 多选。右键可拆分、取出、解散组、移入其他组、合并组、换封面及重命名。合并或解散后，组名按现有分组顺序从「组 000」重新编号。
- **记录**：用「保存分组」和「加载分组」管理自选位置的 JSON 文件，默认名为「照片分组-文件夹名字.json」。
- **移动文件**：用「写入目录」预览实际目标。确认后移动到原目录下的「分组 - 组名」，碰到重名会停止。已加载或保存的记录会同步更新。未分组的照片留在当前位置。
- **格式**：浏览支持 JPEG、PNG、WebP、TIFF 和 BMP。现有 DINOv3 分组支持 JPEG、PNG 和 WebP。

在「整理 → 自动分组 → 运行设备」中可选自动、CPU 或 GPU (CUDA)。默认自动优先使用可用的 CUDA GPU。切换设备仍复用同一份照片特征缓存，只有缺少特征的照片需要在所选设备上运行 DINOv3。

### 选片、配准和对比作品

1. 在整理页进入或选中一个组，点击「组内选片」。左右两侧可以独立选择候选照片，「选为本组封面」会把对应照片用于后续调整。
2. 在整理页选中照片，点 0–5 星按钮或使用右键菜单评分。切换「场景分组／星级分组」可按两种方式查看。0 星为未评分，1 星为考虑删除，2 星为勉强保留，3 星为正常保留，4 星为有设计感，5 星为精选。
3. 在「调整」页从横向缩略图条选组和原片。组默认使用封面。对应点按原片和截图组合自动保存。默认按实际裁切分辨率导出，可在进入实时调整前改用原片分辨率。在实时调整界面点击「保存并输出」即可导出。透视和自由变形的局部倍率会不同，裁切分辨率以画面中心估算。默认输出目录是 `%LOCALAPPDATA%\PhotoManagerDesktop\Adjustments`。
4. 在「对比图」选择组或单张照片及其调整版本，导出上下、左右、分割图或来回渐变的循环 GIF。上下和左右支持自定义外框及中间分隔线的颜色和宽度。
5. 使用「保存分组」记录评分、封面、截图路径和调整版路径。再次加载会恢复关联。截图及调整版文件应保留在记录所指的位置。

设置中的石墨编辑、影院暗室、浅色工作室三种界面主题支持即时切换。实时调整和手动选点默认在程序内打开，可分别改用独立窗口。缩略图下的五星评分默认开启，点击星星评分，右键评分区域清除评分。

## 项目结构

| 目录 | 职责 |
|---|---|
| `src/photomanager/ui` | 浏览、整理、调整、对比图和设置 |
| `src/photomanager/domain` | 分组记录与原片移动 |
| `src/photomanager/storage` | 本地路径、评分和缩略图缓存 |
| `src/photomanager/vision` | DINOv3 推理、图像预处理和分组 |
| `src/photomanager/registration` | 手动选点、透视与自由变形、配准和导出 |
| `tests` | 以临时图片运行的回归测试 |

## 安装和打包

使用 Windows 64 位 Python 3.14（含 Tcl/Tk）。先把所获授权的 DINOv3 ViT-S/16 Transformers 模型的 `config.json` 与 `model.safetensors` 放到项目下的 `models/dinov3-vits16/`。模型不随 Git 仓库分发。首次双击 `build-exe.cmd` 会准备本项目的虚拟环境和 CUDA 依赖。发行目录为 `dist/release_*/PhotoManager/`，请保留整个目录，双击其中的 `PhotoManager.exe`。

打包脚本会复用 `build/incremental/` 下的 PyInstaller 中间文件。Python 环境、依赖或打包脚本变化时，会自动切换到新的工作目录。修改源码后，PyInstaller 会按需重新分析受影响的构建阶段。要重新生成全部中间文件，可运行 `build-exe.cmd --clean`，已有发行目录会保留。

改完界面或现有业务逻辑，双击 `build-quick.cmd`。第一次会创建测试版运行环境，之后只更新同一目录下的 `app.zip`，重新打开脚本输出位置的 `PhotoManager.exe` 即可测试。测试版位于 `dist/quick_*/PhotoManager/`。Python 环境、依赖、外部导入、EXE 图标或本地模型更新时，脚本会准备新运行环境。要强制重建测试版，使用 `build-quick.cmd --clean`。正式发布使用 `build-exe.cmd`。

双击 `dist/dev-launcher/RunPhotoManager.exe` 可直接用项目的 `.venv` 运行当前源码。修改源码后关闭程序，再双击启动器即可。首次生成启动器，或修改了启动器本身时，运行 `scripts/build-dev-launcher.cmd`。启动器可放在项目根目录或项目的子目录。

开发运行和测试可使用已安装依赖的项目虚拟环境：

```powershell
$env:PYTHONPATH = (Join-Path $PWD 'src')
.\.venv\Scripts\python.exe -m photomanager
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 保存调整与导出对比图

在调整界面点「保存调整」，应用会将截图副本、调整后实拍与对齐数据存到本地的 `Adjustments`。重开照片目录后，可在「对比图」直接选用已保存的版本。「另存为」可以将调整后的实拍单独保存到指定位置。

对比图的边框百分比以单张对齐画面的短边为基准。导出比例可用滑条或高、中、低三档调整，分辨率会随选项更新。循环 GIF 的 100% 基准宽度上限为 960 像素。导出成品时可选择保存目录。

## Windows 本地数据

- 新版使用 `%LOCALAPPDATA%\PhotoManagerDesktop`。在设置中可更改缩略图与 DINOv3 特征的共用缓存目录，默认自动写入 `Cache`。点「清理缓存」可清空当前目录的两份缓存，后续使用时自动重建。
- 旧版缓存是 `%LOCALAPPDATA%\PhotoManager\thumbnails.sqlite3` 和 `%LOCALAPPDATA%\PhotoManager\features.sqlite3`。新版目录独立，无需为测试删除其他旧文件。
- `ratings.sqlite3`、`settings.json`、`Points`、`Adjustments` 和另存的分组记录会保存用户数据。导出位置也可以在程序中自选。
