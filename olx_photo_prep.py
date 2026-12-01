# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "PySide6>=6.7.0",
#     "pillow>=10.0.0",
# ]
# ///

import hashlib
import random
import sys
from pathlib import Path

from PIL import Image, ImageEnhance, ImageOps
from PySide6.QtCore import Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

SUPPORTED_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def uniquify_image(
    src_path: Path,
    dst_path: Path,
    crop_pct: float,
    color_jitter: bool,
    flip_h: bool,
    max_side: int = 1600,
) -> None:
    with Image.open(src_path) as img:
        img = ImageOps.exif_transpose(img)

        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "P":
                img = img.convert("RGBA")
            bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
            img = bg
        else:
            img = img.convert("RGB")

        if flip_h:
            img = ImageOps.mirror(img)

        if crop_pct > 0:
            w, h = img.size
            frac = crop_pct / 100.0
            left = int(w * random.uniform(frac * 0.6, frac))
            right = w - int(w * random.uniform(frac * 0.6, frac))
            top = int(h * random.uniform(frac * 0.6, frac))
            bottom = h - int(h * random.uniform(frac * 0.6, frac))
            if right > left + 10 and bottom > top + 10:
                img = img.crop((left, top, right, bottom))

        if color_jitter:
            img = ImageEnhance.Contrast(img).enhance(random.uniform(1.01, 1.05))
            img = ImageEnhance.Color(img).enhance(random.uniform(1.01, 1.05))
            img = ImageEnhance.Brightness(img).enhance(random.uniform(0.98, 1.03))
            img = ImageEnhance.Sharpness(img).enhance(random.uniform(1.02, 1.08))

        if max(img.size) > max_side:
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

        quality = random.randint(88, 92)
        img.save(dst_path, format="JPEG", quality=quality, optimize=True)


class DropListWidget(QListWidget):
    """Список файлів із підтримкою Drag & Drop файлів і папок."""

    def __init__(self, on_files_dropped) -> None:
        super().__init__()
        self._on_files_dropped = on_files_dropped
        self.setAcceptDrops(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths: list[Path] = []
        for url in event.mimeData().urls():
            p = Path(url.toLocalFile())
            if p.is_dir():
                for child in sorted(p.iterdir()):
                    if child.is_file() and child.suffix.lower() in SUPPORTED_EXTS:
                        paths.append(child)
            elif p.is_file() and p.suffix.lower() in SUPPORTED_EXTS:
                paths.append(p)

        if paths:
            self._on_files_dropped(paths)
            event.acceptProposedAction()
        else:
            event.ignore()


class OlxPhotoPrepWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("OLX Photo Uniquifier (Qt6)")
        self.resize(680, 560)
        self.setMinimumSize(600, 480)

        self.selected_files: list[Path] = []
        self._build_ui()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setSpacing(10)
        layout.setContentsMargins(14, 14, 14, 14)

        # --- Верхня панель ---
        top_bar = QHBoxLayout()
        btn_add = QPushButton("Обрати фото...")
        btn_add.clicked.connect(self.select_files)
        btn_remove = QPushButton("Видалити обрані")
        btn_remove.clicked.connect(self.remove_selected)
        btn_clear = QPushButton("Очистити все")
        btn_clear.clicked.connect(self.clear_files)

        self.count_label = QLabel("Обрано: 0 (перетягніть фото або папку нижче)")
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        top_bar.addWidget(btn_add)
        top_bar.addWidget(btn_remove)
        top_bar.addWidget(btn_clear)
        top_bar.addStretch()
        top_bar.addWidget(self.count_label)
        layout.addLayout(top_bar)

        # --- Список із Drag & Drop ---
        self.list_widget = DropListWidget(self.add_paths)
        layout.addWidget(self.list_widget, stretch=1)

        QShortcut(QKeySequence(Qt.Key.Key_Delete), self.list_widget, self.remove_selected)

        # --- Налаштування ---
        opts_box = QGroupBox("Параметри унікалізації")
        opts_layout = QVBoxLayout(opts_box)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Префікс файлів:"))
        self.prefix_edit = QLineEdit("olx_item")
        self.prefix_edit.setMaximumWidth(220)
        row1.addWidget(self.prefix_edit)

        row1.addSpacing(16)
        row1.addWidget(QLabel("Кроп (%):"))
        self.crop_spin = QDoubleSpinBox()
        self.crop_spin.setRange(0.0, 8.0)
        self.crop_spin.setSingleStep(0.5)
        self.crop_spin.setValue(2.5)
        row1.addWidget(self.crop_spin)
        row1.addStretch()
        opts_layout.addLayout(row1)

        row2 = QHBoxLayout()
        self.dedup_cb = QCheckBox("Видаляти дублікати (SHA-256)")
        self.dedup_cb.setChecked(True)
        self.color_cb = QCheckBox("Корекція кольору/контрасту")
        self.color_cb.setChecked(True)
        self.flip_cb = QCheckBox("Дзеркально (обережно з текстом)")
        self.flip_cb.setChecked(False)

        row2.addWidget(self.dedup_cb)
        row2.addWidget(self.color_cb)
        row2.addWidget(self.flip_cb)
        row2.addStretch()
        opts_layout.addLayout(row2)

        layout.addWidget(opts_box)

        # --- Запуск та прогрес ---
        action_bar = QHBoxLayout()
        self.run_btn = QPushButton("Унікалізувати та зберегти")
        self.run_btn.setMinimumHeight(34)
        self.run_btn.clicked.connect(self.process_files)

        self.progress = QProgressBar()
        self.progress.setValue(0)

        action_bar.addWidget(self.run_btn)
        action_bar.addWidget(self.progress, stretch=1)
        layout.addLayout(action_bar)

        # --- Лог ---
        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(130)
        self.log_box.setStyleSheet("font-family: monospace;")
        layout.addWidget(self.log_box)

    def _update_count(self) -> None:
        n = len(self.selected_files)
        hint = " (перетягніть фото або папку нижче)" if n == 0 else ""
        self.count_label.setText(f"Обрано: {n}{hint}")

    def log(self, msg: str) -> None:
        self.log_box.append(msg)
        QApplication.processEvents()

    def add_paths(self, paths: list[Path]) -> None:
        existing = set(self.selected_files)
        added = 0
        for p in paths:
            if p not in existing:
                self.selected_files.append(p)
                self.list_widget.addItem(p.name)
                existing.add(p)
                added += 1
        self._update_count()
        if added:
            self.log(f"Додано файлів: {added}")

    def select_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Оберіть фотографії товару",
            "",
            "Зображення (*.jpg *.jpeg *.png *.webp);;Усі файли (*)",
        )
        if files:
            self.add_paths([Path(f) for f in files])

    def remove_selected(self) -> None:
        selected_rows = sorted(
            {idx.row() for idx in self.list_widget.selectedIndexes()},
            reverse=True,
        )
        for row in selected_rows:
            self.list_widget.takeItem(row)
            del self.selected_files[row]
        self._update_count()

    def clear_files(self) -> None:
        self.selected_files.clear()
        self.list_widget.clear()
        self._update_count()

    def process_files(self) -> None:
        if not self.selected_files:
            QMessageBox.warning(self, "Немає файлів", "Спочатку додайте або перетягніть фотографії.")
            return

        prefix = self.prefix_edit.text().strip() or "olx_item"
        out_dir = self.selected_files[0].parent / f"olx_ready_{prefix}"
        out_dir.mkdir(parents=True, exist_ok=True)

        self.progress.setMaximum(len(self.selected_files))
        self.progress.setValue(0)
        self.run_btn.setEnabled(False)
        self.log(f"--- Старт обробки ({len(self.selected_files)} файлів) ---")

        seen_hashes: set[str] = set()
        saved_count = 0
        skipped_dups = 0

        try:
            for idx, src in enumerate(self.selected_files, start=1):
                try:
                    if self.dedup_cb.isChecked():
                        digest = file_sha256(src)
                        if digest in seen_hashes:
                            skipped_dups += 1
                            self.log(f"[ДУБЛІКАТ] Пропущено: {src.name}")
                            self.progress.setValue(idx)
                            continue
                        seen_hashes.add(digest)

                    saved_count += 1
                    dst = out_dir / f"{prefix}_{saved_count:02d}.jpg"
                    uniquify_image(
                        src_path=src,
                        dst_path=dst,
                        crop_pct=self.crop_spin.value(),
                        color_jitter=self.color_cb.isChecked(),
                        flip_h=self.flip_cb.isChecked(),
                    )
                    self.log(f"[OK] {src.name} -> {dst.name}")
                except Exception as exc:
                    self.log(f"[ПОМИЛКА] {src.name}: {exc}")

                self.progress.setValue(idx)
                QApplication.processEvents()
        finally:
            self.run_btn.setEnabled(True)

        self.log(f"Готово! Збережено: {saved_count}, дублікатів пропущено: {skipped_dups}.")
        self.log(f"Папка: {out_dir}")
        QMessageBox.information(
            self,
            "Готово",
            f"Оброблено: {saved_count}\nДублікатів пропущено: {skipped_dups}\n\nЗбережено в:\n{out_dir}",
        )


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = OlxPhotoPrepWindow()
    window.show()
    sys.exit(app.exec())
