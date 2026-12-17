# PhotoManager

[简体中文](README.md) · **English**

PhotoManager is a local Windows photo organizer and anime location photography toolkit. Browse originals, group photos by composition with DINOv3, find real-world photos that match anime screenshots, align the images, and export comparisons. Photos, inference, workspace data, and exports stay on your computer.

## Quick start

| Goal | Where to start |
| --- | --- |
| Browse camera originals | Open a folder in Browse. Set both source folders if RAW and JPEG files are stored separately. |
| Group and organize photos | Open Organize, group automatically or manually, then preview the disk changes before confirming. |
| Find photos that match an anime screenshot | Import screenshots in Pilgrimage, run AI Search, and add matching photos. |
| Adjust or export a comparison | Save an adjustment in the pairing workspace, then open Export. You can also load files directly in Export. |

For a release build, extract the entire PhotoManager folder and launch `PhotoManager.exe`. In a prepared development checkout, launch `RunPhotoManager.exe` to run the current source using the existing `.venv`.

## Browse originals

![Browse view showing case4 photos](docs/screenshots/browse.png)

Enter a folder path or use the built-in or native Windows folder tree. Sort by name, capture time, or file type. Files without EXIF capture time use their modification time. Thumbnails load on demand and are cached. Open full-resolution previews inline or in a separate window, fit to the window or view at 100%, and navigate with the keyboard, image edges, thumbnails, or slider.

Changes in the active folder and its separately configured RAW folder are batched and scanned in the background. Manual refresh is also available.

Browse supports JPEG, PNG, WebP, TIFF, BMP, and camera RAW formats that LibRaw can decode. DINOv3 supports JPEG, PNG, WebP, and RAW inputs. HEIC, HEIF, and HIF are currently outside the browsing and pairing workflow.

### RAW + JPEG

Source formats can be detected automatically or selected manually. A uniquely matching RAW and JPEG with the same base name are treated as one photo, whether stored together or in separate folders. Browsing and grouping use the JPEG by default, and the full-size viewer can switch to RAW. Ambiguous matches remain separate.

Common RAW formats include NEF, CR2, CR3, ARW, and DNG. iPhone ProRAW and Android DNG files follow the same pairing rules. Full-size decoding depends on the camera and file encoding.

## Organize, review, and write to disk

![Organize view showing composition groups and their covers](docs/screenshots/organize.png)

- **Automatic grouping** uses DINOv3 composition features to group photos and choose covers. Choose Auto, CPU, or CUDA. Auto prefers CUDA when available, and devices share the feature cache.
- **Manual organization** supports folder and list views, Ctrl or Shift multi-selection, splitting, moving, merging, disbanding, renaming, and changing covers. The group review workspace compares candidates side by side.
- **Ratings** range from 0 to 5 stars. Browse by scene or rating. Ratings follow moves made by the application.
- **Workspace and archives** restore the last working folder and organization state. Save or load JSON archives containing groups, covers, ratings, RAW pairs, and adjustment paths. Keep the referenced originals, screenshots, and adjusted files available.
- **Missing files** stay marked in their groups after external moves or renames. Restore the original path to recover the link, or remove a permanently deleted member from its group. The write preview lists missing files by group and blocks confirmation.
- **Write and undo** previews actual destinations before moving originals. Move JPEG or RAW alone, or store paired files together or separately. You can move XMP sidecars, set folder icons from group covers, and undo recorded moves. In separate storage, a shared XMP follows the RAW by default and a JPEG-specific `filename.JPG.xmp` follows the JPEG.

## Pilgrimage search and pairing

![Pilgrimage view with screenshot, AI recommendations, and paired photos](docs/screenshots/pilgrimage.png)

Import one or more screenshots or import from a folder. Filter them by matching status. AI Search ranks local photos against a screenshot using DINOv3. Search by group covers or across all photos, adjust the recommendation threshold, inspect group members, or select photos manually.

Each screenshot can be paired with multiple photos. Open the pairing and adjustment workspace to compare them, apply ratings, and save adjustment versions. Recommendations and pairs are saved in the folder's pilgrimage workspace.

## Review and adjust

![Adjustment workspace showing the reference, photo, and editing controls](docs/screenshots/adjust.png)

- **Alignment** supports manual corresponding points, translation, scaling, rotation, perspective correction, and free deformation with a 3×3 grid.
- **Comparison** supports side-by-side, single-image, and overlay views, with opacity control, synchronized zoom, and before/after previews.
- **Color and cutouts** support color matching and layer-based adjustments to cutout subjects.
- **Versions** support drafts and multiple named adjustment versions. Export can use the original or a saved adjustment. Adjusted versions are saved separately from originals.

## Export

![Export view showing a stacked comparison and output settings](docs/screenshots/export.png)

- **Sources** include saved pilgrimage pairs and adjustment versions, manually selected reference and photo files, and single-photo exports.
- **Layouts** include stacked, side-by-side, split, looping crossfade GIF, and single-image export. Set border color and width for stacked and side-by-side layouts, split angle and position, or GIF timing and looping.
- **Resolution** includes actual crop, original size, and 1080p presets, plus a slider and width and height fields. Standard 1080p comparisons use a 1920×1080 frame per image and fill it with a proportional center crop. Borders add to the total size. Screenshots that require cropping show a notice.
- **Templates** let you configure the canvas, photo windows, backgrounds, and image layers. Adjust layer order, position, scale, rotation, and opacity, then save a reusable template.

## Settings and local data

Choose the dark cinema or light studio theme. Configure preview placement, click behavior, shooting information, and rating display. Point selection and live adjustments can open inline or in a separate window. Thumbnail and DINOv3 feature caches can be moved or cleared separately.

The default data folder is `%LOCALAPPDATA%\PhotoManagerDesktop`. It contains settings, session data, ratings, workspaces, pilgrimage records, adjustment versions, and caches. When backing up work, keep the originals, screenshots, adjusted files, and exported group JSON archives.

## Development and packaging

Use 64-bit Windows and Python 3.14 with Tcl/Tk. Place authorized DINOv3 ViT-S/16 Transformers model files, `config.json` and `model.safetensors`, in `models/dinov3-vits16/`. Model weights are distributed separately from the repository.

| Entry point | Purpose |
| --- | --- |
| `RunPhotoManager.exe` | Run the current source using `.venv`. Close and reopen the app after source changes. Build the launcher with `scripts/build-dev-launcher.cmd`. |
| `build-quick.cmd` | Build or update a test package under `dist/quick_*/PhotoManager/`. If the runtime can be reused, only `app.zip` is updated. |
| `build-exe.cmd` | Prepare dependencies and create a PyInstaller release under `dist/release_*/PhotoManager/`. Keep the complete release folder together. |

Builds reuse intermediate files. Pass `--clean` for a clean build. Nikon HE and HE★ full-size RAW decoding can use the standalone LibRaw decoder built with the release. From a prepared source environment, run `.\.venv\Scripts\python.exe scripts\build_raw_decoder.py` to build it.

```powershell
$env:PYTHONPATH = (Join-Path $PWD 'src')
.\.venv\Scripts\python.exe -m photomanager
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

| Path | Purpose |
| --- | --- |
| `src/photomanager/ui` | Browse, Organize, Pilgrimage, Export, and Settings |
| `src/photomanager/domain` | Photo sources, pairing, group records, and move planning |
| `src/photomanager/storage` | Sessions, ratings, pilgrimage data, caches, and undo records |
| `src/photomanager/vision` | RAW decoding, feature extraction, grouping, and matching |
| `src/photomanager/registration` | Point selection, alignment, geometric transforms, color, and cutouts |
| `tests` | Regression tests using temporary data |

## Credits

- **Meta DINOv3** provides image features for composition grouping and screenshot search. Users supply the model weights.
- **Python and Tcl/Tk** power the desktop interface. Image processing, RAW decoding, and inference use Pillow, OpenCV, rawpy / LibRaw, PyTorch, TorchVision, and Transformers. See [pyproject.toml](pyproject.toml) for dependency versions.

## License

PhotoManager currently has no declared project code license. Third-party dependencies, DINOv3 weights, and demonstration materials are subject to their respective licenses or permissions.
