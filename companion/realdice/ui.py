"""Real Dice Cam window: camera preview, roll input, settings, dataset."""

from __future__ import annotations

import argparse
import ctypes
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QObject, QPoint, QProcess, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QIntValidator, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QRubberBand, QSizePolicy, QTabWidget, QVBoxLayout, QWidget,
)

from . import clicker
from .camera import Camera, probe_cameras
from .config import Config, app_dir
from .dataset import Dataset, imread, imwrite
from .motion import Event, MotionParams, ThrowDetector
from .protocol import dice_needed
from .recognizer import Recognizer
from .servers import EventsServer, PendingRoll, RollServer

log = logging.getLogger("realdice")

MODE_NAMES = {"normal": "обычный бросок", "advantage": "с преимуществом", "disadvantage": "с помехой"}
STATE_NAMES = {ThrowDetector.WAITING: "ожидание", ThrowDetector.ROLLING: "катится"}


class Bridge(QObject):
    """Signals from pipe threads into the UI thread."""

    roll_requested = Signal(object)
    game_rolled = Signal(int, object)
    log_line = Signal(str)


class _QtLogHandler(logging.Handler):
    def __init__(self, bridge: Bridge):
        super().__init__()
        self.bridge = bridge

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.bridge.log_line.emit(self.format(record))
        except RuntimeError:
            pass  # window already gone


@dataclass
class RollSession:
    source: str  # "game" | "test" | "train"
    mode: str = "normal"
    pending: PendingRoll | None = None
    values: list[int] = field(default_factory=list)
    crop: np.ndarray | None = None
    frame: np.ndarray | None = None
    prediction: list[tuple[int, float]] = field(default_factory=list)

    @property
    def need(self) -> int:
        return 1 if self.source == "train" else dice_needed(self.mode)


class PreviewLabel(QLabel):
    """Camera preview; can select the tray zone with the mouse."""

    roi_selected = Signal(tuple)

    def __init__(self) -> None:
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(QSize(320, 180))
        self.setStyleSheet("background:#111; color:#bbb;")
        self.selecting = False
        self.img_rect = QRect()
        self._band = QRubberBand(QRubberBand.Shape.Rectangle, self)
        self._origin = QPoint()

    def mousePressEvent(self, e):
        if self.selecting and self.img_rect.contains(e.position().toPoint()):
            self._origin = e.position().toPoint()
            self._band.setGeometry(QRect(self._origin, QSize()))
            self._band.show()

    def mouseMoveEvent(self, e):
        if self.selecting and self._band.isVisible():
            self._band.setGeometry(QRect(self._origin, e.position().toPoint()).normalized())

    def mouseReleaseEvent(self, e):
        if not (self.selecting and self._band.isVisible()):
            return
        self._band.hide()
        r = QRect(self._origin, e.position().toPoint()).normalized().intersected(self.img_rect)
        self.selecting = False
        self.unsetCursor()
        if r.width() < 10 or r.height() < 10 or self.img_rect.width() == 0:
            return
        ir = self.img_rect
        self.roi_selected.emit((
            (r.x() - ir.x()) / ir.width(), (r.y() - ir.y()) / ir.height(),
            r.width() / ir.width(), r.height() / ir.height(),
        ))


class MainWindow(QMainWindow):
    def __init__(self, cfg: Config, spawner_pid: int | None = None, base_dir: Path | None = None):
        super().__init__()
        self.cfg = cfg
        if base_dir is not None:
            self.data_dir, self.model_dir = base_dir / "data", base_dir / "model"
        else:
            self.data_dir = cfg.resolve(cfg.get("paths", "data"))
            self.model_dir = cfg.resolve(cfg.get("paths", "model"))
        self.mod_ini = cfg.resolve(cfg.get("game", "mod_ini"))
        self.dataset = Dataset(self.data_dir)
        self.recognizer = Recognizer(self.model_dir)
        self.camera = Camera()
        self.detector = ThrowDetector(MotionParams.from_dict(cfg.section("motion")), self._roi_from_cfg())
        bg = imread(self.data_dir / "background.png") if (self.data_dir / "background.png").is_file() else None
        if bg is not None:
            self.detector.set_background(bg)
        self.session: RollSession | None = None
        self.last_frame: np.ndarray | None = None
        self._last_frame_id = -1
        self._train_process: QProcess | None = None

        self.bridge = Bridge()
        self.bridge.roll_requested.connect(self.on_roll_requested)
        self.bridge.game_rolled.connect(self.on_game_rolled)
        handler = _QtLogHandler(self.bridge)
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
        logging.getLogger().addHandler(handler)

        self.roll_server = RollServer(
            on_request=self.bridge.roll_requested.emit,
            on_click=lambda mode: clicker.click_dice_button(mode, self.mod_ini),
            timeout_seconds=cfg.getf("game", "roll_timeout_seconds"),
        )
        self.events_server = EventsServer(on_resolved=self._on_resolved_from_pipe)

        self._build_ui()
        self.bridge.log_line.connect(self.log_view.appendPlainText)
        self._apply_on_top(cfg.getb("ui", "always_on_top"))

        self.roll_server.start()
        self.events_server.start()
        self.connect_camera()
        self.refresh_counts()
        self.refresh_model_info()
        self.end_session("Жду проверку в игре")

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.on_tick)
        self.timer.start(30)

        if spawner_pid:
            self._spawner = spawner_pid
            self.spawner_timer = QTimer(self)
            self.spawner_timer.timeout.connect(self._check_spawner)
            self.spawner_timer.start(2000)

    # ------------------------------------------------------------------ UI build
    def _build_ui(self) -> None:
        self.setWindowTitle("Real Dice Cam")
        self.resize(560, 640)
        tabs = QTabWidget()
        self.tabs = tabs
        self.setCentralWidget(tabs)

        # --- roll tab
        roll = QWidget()
        v = QVBoxLayout(roll)
        self.preview = PreviewLabel()
        self.preview.roi_selected.connect(self.on_roi_selected)
        v.addWidget(self.preview, 1)

        self.status = QLabel()
        self.status.setWordWrap(True)
        f = QFont()
        f.setPointSize(13)
        f.setBold(True)
        self.status.setFont(f)
        v.addWidget(self.status)

        self.mode_label = QLabel()
        v.addWidget(self.mode_label)

        row = QHBoxLayout()
        self.crop_view = QLabel()
        self.crop_view.setFixedSize(96, 96)
        self.crop_view.setStyleSheet("background:#222;")
        row.addWidget(self.crop_view)
        col = QVBoxLayout()
        inrow = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setValidator(QIntValidator(1, 20, self))
        self.input.setPlaceholderText("1–20")
        fi = QFont()
        fi.setPointSize(22)
        fi.setBold(True)
        self.input.setFont(fi)
        self.input.setMaximumWidth(110)
        self.input.returnPressed.connect(self.submit)
        inrow.addWidget(self.input)
        self.send_btn = QPushButton("Отправить (Enter)")
        self.send_btn.clicked.connect(self.submit)
        inrow.addWidget(self.send_btn)
        col.addLayout(inrow)
        btnrow = QHBoxLayout()
        self.reanalyze_btn = QPushButton("Перебросить анализ")
        self.reanalyze_btn.clicked.connect(self.reanalyze)
        btnrow.addWidget(self.reanalyze_btn)
        self.electronic_btn = QPushButton("Электронный бросок")
        self.electronic_btn.clicked.connect(self.electronic)
        btnrow.addWidget(self.electronic_btn)
        col.addLayout(btnrow)
        row.addLayout(col, 1)
        v.addLayout(row)
        tabs.addTab(roll, "Бросок")

        # --- settings tab
        settings = QWidget()
        sv = QVBoxLayout(settings)

        cam = QGroupBox("Камера телефона")
        cf = QHBoxLayout(cam)
        self.source_box = QComboBox()
        self.source_box.setEditable(True)
        self.source_box.addItem(self.cfg.get("camera", "source"))
        cf.addWidget(self.source_box, 1)
        b = QPushButton("Найти камеры")
        b.clicked.connect(self.find_cameras)
        cf.addWidget(b)
        b = QPushButton("Подключить")
        b.clicked.connect(self.on_connect_clicked)
        cf.addWidget(b)
        sv.addWidget(cam)

        zone = QGroupBox("Стол")
        zf = QGridLayout(zone)
        b = QPushButton("Выделить зону броска")
        b.clicked.connect(self.start_roi_selection)
        zf.addWidget(b, 0, 0)
        b = QPushButton("Весь кадр")
        b.clicked.connect(lambda: self.on_roi_selected((0.0, 0.0, 1.0, 1.0)))
        zf.addWidget(b, 0, 1)
        b = QPushButton("Запомнить пустой стол")
        b.clicked.connect(self.capture_background)
        zf.addWidget(b, 1, 0)
        self.bg_label = QLabel()
        zf.addWidget(self.bg_label, 1, 1)
        sv.addWidget(zone)

        sens = QGroupBox("Чувствительность")
        sf = QFormLayout(sens)
        self.throw_spin = QDoubleSpinBox()
        self.throw_spin.setRange(0.05, 5.0)
        self.throw_spin.setSingleStep(0.05)
        self.throw_spin.setSuffix(" % кадра")
        self.throw_spin.setValue(self.detector.p.throw_fraction * 100)
        self.throw_spin.valueChanged.connect(self.on_params_changed)
        sf.addRow("Порог движения (бросок):", self.throw_spin)
        self.settle_spin = QDoubleSpinBox()
        self.settle_spin.setRange(0.2, 3.0)
        self.settle_spin.setSingleStep(0.1)
        self.settle_spin.setSuffix(" с")
        self.settle_spin.setValue(self.detector.p.settle_seconds)
        self.settle_spin.valueChanged.connect(self.on_params_changed)
        sf.addRow("Кубик лежит неподвижно:", self.settle_spin)
        self.dark_spin = QDoubleSpinBox()
        self.dark_spin.setRange(0.2, 0.95)
        self.dark_spin.setSingleStep(0.05)
        self.dark_spin.setValue(self.detector.p.dark_ratio)
        self.dark_spin.valueChanged.connect(self.on_params_changed)
        sf.addRow("Тень темнее стола не более чем в:", self.dark_spin)
        sv.addWidget(sens)

        win = QGroupBox("Окно")
        wf = QVBoxLayout(win)
        self.on_top_box = QCheckBox("Поверх всех окон")
        self.on_top_box.setChecked(self.cfg.getb("ui", "always_on_top"))
        self.on_top_box.toggled.connect(self.on_top_toggled)
        wf.addWidget(self.on_top_box)
        self.focus_box = QCheckBox("После отправки возвращать фокус в игру")
        self.focus_box.setChecked(self.cfg.getb("ui", "return_focus_to_game"))
        self.focus_box.toggled.connect(lambda on: self._save("ui", "return_focus_to_game", on))
        wf.addWidget(self.focus_box)
        sv.addWidget(win)

        test = QGroupBox("Проверка без игры")
        tf = QHBoxLayout(test)
        b = QPushButton("Тестовый бросок")
        b.clicked.connect(lambda: self.start_session(RollSession("test", "normal")))
        tf.addWidget(b)
        b = QPushButton("Тест с преимуществом")
        b.clicked.connect(lambda: self.start_session(RollSession("test", "advantage")))
        tf.addWidget(b)
        sv.addWidget(test)
        sv.addStretch(1)
        tabs.addTab(settings, "Настройки")

        # --- dataset tab
        dset = QWidget()
        dv = QVBoxLayout(dset)
        dv.addWidget(QLabel(
            "Каждый подтверждённый бросок сохраняется как пример для обучения.\n"
            "Для начала нужно хотя бы по 5 снимков каждой грани (~100–150 бросков)."
        ))
        grid = QGridLayout()
        self.count_labels: dict[int, QLabel] = {}
        for i in range(20):
            lbl = QLabel()
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("border:1px solid #888; padding:4px;")
            grid.addWidget(lbl, i // 5, i % 5)
            self.count_labels[i + 1] = lbl
        dv.addLayout(grid)
        self.total_label = QLabel()
        dv.addWidget(self.total_label)
        self.collect_btn = QPushButton("Режим сбора данных: бросать и подписывать без игры")
        self.collect_btn.setCheckable(True)
        self.collect_btn.toggled.connect(self.on_collect_toggled)
        dv.addWidget(self.collect_btn)
        self.train_btn = QPushButton("Переобучить модель")
        self.train_btn.clicked.connect(self.train_model)
        dv.addWidget(self.train_btn)
        self.model_label = QLabel()
        self.model_label.setWordWrap(True)
        dv.addWidget(self.model_label)
        dv.addStretch(1)
        tabs.addTab(dset, "Датасет")

        # --- log tab
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        tabs.addTab(self.log_view, "Журнал")

        self._update_bg_label()

    # ------------------------------------------------------------------ settings
    def _save(self, section: str, key: str, value) -> None:
        self.cfg.set(section, key, value)
        self.cfg.save()

    def _roi_from_cfg(self) -> tuple[float, float, float, float]:
        return tuple(self.cfg.getf("roi", k) for k in ("x", "y", "w", "h"))  # type: ignore[return-value]

    def _apply_on_top(self, on: bool) -> None:
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)

    def on_top_toggled(self, on: bool) -> None:
        self._save("ui", "always_on_top", on)
        self._apply_on_top(on)
        self.show()

    def on_params_changed(self) -> None:
        p = self.detector.p
        p.throw_fraction = self.throw_spin.value() / 100
        p.settle_seconds = self.settle_spin.value()
        p.dark_ratio = self.dark_spin.value()
        self.cfg.set("motion", "throw_fraction", f"{p.throw_fraction:.5f}")
        self.cfg.set("motion", "settle_seconds", f"{p.settle_seconds:.2f}")
        self.cfg.set("motion", "dark_ratio", f"{p.dark_ratio:.2f}")
        self.cfg.save()

    def find_cameras(self) -> None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.camera.close()
        try:
            found = probe_cameras()
        finally:
            QApplication.restoreOverrideCursor()
        self.source_box.clear()
        for idx, _w, _h in found:
            self.source_box.addItem(str(idx))
        log.info("Cameras found: %s", ", ".join(f"#{i} {w}x{h}" for i, w, h in found) or "none")
        if not found:
            self.source_box.addItem(self.cfg.get("camera", "source"))
        self.connect_camera()

    def on_connect_clicked(self) -> None:
        self._save("camera", "source", self.source_box.currentText().strip() or "0")
        self.connect_camera()

    def connect_camera(self) -> None:
        self.camera.open(
            self.cfg.get("camera", "source"), self.cfg.geti("camera", "width"), self.cfg.geti("camera", "height")
        )
        self._last_frame_id = -1

    def start_roi_selection(self) -> None:
        self.tabs.setCurrentIndex(0)
        self.preview.selecting = True
        self.preview.setCursor(Qt.CursorShape.CrossCursor)
        self.status.setText("Обведи мышкой на видео место, куда бросаешь кубик")

    def on_roi_selected(self, roi: tuple) -> None:
        for k, val in zip(("x", "y", "w", "h"), roi):
            self.cfg.set("roi", k, f"{val:.4f}")
        self.cfg.save()
        self.detector.set_roi(roi)
        self.status.setText("Зона сохранена")

    def capture_background(self) -> None:
        if self.last_frame is None:
            QMessageBox.warning(self, "Real Dice Cam", "Нет кадра с камеры")
            return
        self.detector.set_background(self.last_frame)
        imwrite(self.data_dir / "background.png", self.last_frame)
        self._update_bg_label()
        log.info("Empty-table background saved")

    def _update_bg_label(self) -> None:
        ok = self.detector.background is not None
        self.bg_label.setText("пустой стол запомнен" if ok else "⚠ убери кубик и запомни пустой стол")

    # ------------------------------------------------------------------ dataset / model
    def refresh_counts(self) -> None:
        counts = self.dataset.counts()
        for v, lbl in self.count_labels.items():
            n = counts[v]
            lbl.setText(f"<b>{v}</b><br>{n}")
            lbl.setStyleSheet(
                "border:1px solid #888; padding:4px; color:#eee; background:%s;" % ("#5a2e2e" if n < 5 else "#2e5a36")
            )
        self.total_label.setText(f"Всего снимков: {sum(counts.values())}")

    def refresh_model_info(self) -> None:
        if not self.recognizer.available:
            self.model_label.setText("Модели пока нет: числа вводятся вручную, снимки копятся.")
            return
        m = self.recognizer.meta
        acc = m.get("holdout_accuracy")
        acc_txt = f", точность на проверке {acc * 100:.0f}% ({m.get('holdout_n')} шт.)" if acc else ""
        self.model_label.setText(f"Модель от {m.get('trained_at', '?')}: {m.get('samples', '?')} снимков{acc_txt}.")

    def _train_command(self) -> tuple[str, Path] | None:
        if not getattr(sys, "frozen", False):
            return sys.executable, app_dir() / "train.py"
        python, script = self.cfg.get("train", "python"), self.cfg.get("train", "script")
        if python and script and Path(python).is_file() and Path(script).is_file():
            return python, Path(script)
        return None

    def train_model(self) -> None:
        if self._train_process is not None:
            return
        cmd = self._train_command()
        if cmd is None:
            QMessageBox.information(
                self, "Real Dice Cam",
                "Для обучения нужен Python с torch и исходники компаньона.\n"
                "Укажи их в config.ini, раздел [train]: python=… и script=…\\train.py",
            )
            return
        python, script = cmd
        self.tabs.setCurrentIndex(3)
        proc = QProcess(self)
        proc.setWorkingDirectory(str(script.parent))
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(
            lambda: self.log_view.appendPlainText(bytes(proc.readAllStandardOutput()).decode("utf-8", "replace").rstrip())
        )
        proc.finished.connect(self._on_train_finished)
        self._train_process = proc
        self.train_btn.setEnabled(False)
        self.train_btn.setText("Обучение идёт…")
        env = proc.processEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        proc.setProcessEnvironment(env)
        proc.start(python, [str(script), "--data", str(self.data_dir), "--out", str(self.model_dir)])

    def _on_train_finished(self, code: int, _status) -> None:
        self._train_process = None
        self.train_btn.setEnabled(True)
        self.train_btn.setText("Переобучить модель")
        if code == 0:
            self.recognizer.reload()
            log.info("Training finished, model reloaded")
        else:
            log.warning("Training finished with code %s", code)
        self.refresh_model_info()

    # ------------------------------------------------------------------ roll flow
    def on_roll_requested(self, pending: PendingRoll) -> None:
        log.info("Game asks for a roll: %s, generation %s", pending.mode, pending.generation)
        if self.collect_btn.isChecked():
            self.collect_btn.blockSignals(True)
            self.collect_btn.setChecked(False)
            self.collect_btn.blockSignals(False)
        self.start_session(RollSession("game", pending.mode, pending))
        self.bring_to_front()

    def _on_resolved_from_pipe(self, generation: int, natural: int | None) -> None:
        self.roll_server.cancel_generation(generation)
        self.bridge.game_rolled.emit(generation, natural)

    def on_game_rolled(self, generation: int, natural) -> None:
        s = self.session
        if s and s.pending and s.pending.generation == generation:
            self.end_session(f"Игра бросила сама: {natural}" if natural else "Игра бросила сама")

    def start_session(self, s: RollSession) -> None:
        if self.session and self.session.pending and self.session.pending is not s.pending:
            self.session.pending.cancel("superseded")
        self.session = s
        self.detector.reset()
        self.input.clear()
        self.crop_view.clear()
        for w in (self.input, self.send_btn, self.reanalyze_btn, self.electronic_btn):
            w.setEnabled(True)
        self.electronic_btn.setVisible(s.source != "train")
        self._update_mode_label()
        self.status.setText(self._throw_prompt())
        self.tabs.setCurrentIndex(0)
        self.input.setFocus()

    def _throw_prompt(self) -> str:
        s = self.session
        if s is None:
            return ""
        if self.detector.background is None:
            hint = " (сначала запомни пустой стол в настройках)"
        else:
            hint = ""
        if s.need == 2:
            return f"Бросай d20 — бросок {len(s.values) + 1} из 2{hint}"
        return f"Бросай d20{hint}"

    def _update_mode_label(self) -> None:
        s = self.session
        if s is None:
            self.mode_label.setText("")
            return
        src = {"game": "Проверка в игре", "test": "Тестовый бросок", "train": "Сбор данных"}[s.source]
        txt = src if s.source == "train" else f"{src}: {MODE_NAMES.get(s.mode, s.mode)}"
        if s.values:
            txt += " · уже: " + ", ".join(map(str, s.values))
        self.mode_label.setText(txt)

    def end_session(self, message: str) -> None:
        self.session = None
        self.status.setText(message)
        self.mode_label.setText("")
        for w in (self.input, self.send_btn, self.reanalyze_btn, self.electronic_btn):
            w.setEnabled(False)

    def submit(self) -> None:
        s = self.session
        if s is None:
            return
        text = self.input.text().strip()
        if not text.isdigit() or not 1 <= int(text) <= 20:
            self.status.setText("Нужно число от 1 до 20")
            return
        value = int(text)
        if s.crop is not None:
            top = s.prediction[0] if s.prediction else (None, None)
            self.dataset.add(value, s.crop, s.frame, top[0], top[1])
            self.refresh_counts()
        s.values.append(value)
        s.crop, s.frame, s.prediction = None, None, []
        self.input.clear()
        self.crop_view.clear()
        self._update_mode_label()

        if len(s.values) < s.need:
            self.detector.reset()
            self.status.setText(self._throw_prompt())
            return

        if s.source == "game" and s.pending:
            if s.pending.resolve_dice(s.values):
                log.info("Sent to the game: %s", s.values)
                self.end_session(f"Отправлено в игру: {', '.join(map(str, s.values))}")
                if self.cfg.getb("ui", "return_focus_to_game"):
                    clicker.focus_bg3()
            else:
                self.end_session("Этот бросок уже неактуален")
        elif s.source == "test":
            self.end_session(f"Тестовый бросок: {', '.join(map(str, s.values))}")
        else:  # train: keep collecting
            self.start_session(RollSession("train"))
            self.status.setText(f"Сохранено: {value}. Бросай ещё")

    def electronic(self) -> None:
        s = self.session
        if s is None:
            return
        if s.source == "game" and s.pending:
            s.pending.resolve_electronic()
            log.info("Electronic roll chosen")
            self.end_session("Электронный бросок: бросает игра")
            if self.cfg.getb("ui", "return_focus_to_game"):
                clicker.focus_bg3()
        else:
            self.end_session("Тест отменён")

    def reanalyze(self) -> None:
        s = self.session
        if s is None:
            return
        s.crop, s.frame, s.prediction = None, None, []
        self.detector.reset()
        self.input.clear()
        self.crop_view.clear()
        self.status.setText(self._throw_prompt())

    def on_collect_toggled(self, on: bool) -> None:
        if on:
            self.start_session(RollSession("train"))
        elif self.session and self.session.source == "train":
            self.end_session("Сбор данных остановлен")

    # ------------------------------------------------------------------ frames
    def on_tick(self) -> None:
        frame_id, frame, ts = self.camera.latest()
        if frame is None:
            if self.camera.error:
                self.preview.setText(f"Нет видео: {self.camera.error}\nНастройки → Камера")
            return
        if frame_id == self._last_frame_id:
            return
        self._last_frame_id = frame_id
        self.last_frame = frame
        for ev in self.detector.update(frame, ts):
            self.handle_event(ev)
        self.render_preview(frame)

    def handle_event(self, ev: Event) -> None:
        s = self.session
        if ev.kind != "throw":
            log.info("Detector: %s %s", ev.kind, ev.note)
        if s is None:
            return
        if ev.kind == "throw":
            self.status.setText("Кубик катится…")
        elif ev.kind == "cleared":
            self.status.setText(self._throw_prompt())
        elif ev.kind == "settled" and ev.crop is not None:
            s.crop, s.frame = ev.crop, ev.frame
            self._show_crop(ev.crop)
            s.prediction = self.recognizer.predict(ev.crop) if self.recognizer.available else []
            if s.prediction:
                best, p = s.prediction[0]
                others = ", ".join(f"{v} ({q * 100:.0f}%)" for v, q in s.prediction[1:])
                self.input.setText(str(best))
                self.status.setText(f"Распознано: {best} ({p * 100:.0f}%) · другие варианты: {others}. Enter, если верно")
            else:
                self.status.setText("Кубик остановился: введи выпавшее число и нажми Enter")
            self.input.setFocus()
            self.input.selectAll()
        elif ev.kind == "ignored":
            self.status.setText(f"{self._throw_prompt()} · {ev.note}")

    def _show_crop(self, crop: np.ndarray) -> None:
        rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
        img = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0], QImage.Format.Format_RGB888).copy()
        self.crop_view.setPixmap(QPixmap.fromImage(img).scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio))

    def render_preview(self, frame: np.ndarray) -> None:
        h, w = frame.shape[:2]
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img = QImage(rgb.data, w, h, rgb.strides[0], QImage.Format.Format_RGB888)
        size = self.preview.size()
        pm = QPixmap.fromImage(img).scaled(
            size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation
        )
        k = pm.width() / w
        p = QPainter(pm)
        x0, y0, x1, y1 = self.detector.roi_rect(frame.shape)
        p.setPen(QPen(QColor(0, 200, 255), 2))
        p.drawRect(int(x0 * k), int(y0 * k), int((x1 - x0) * k) - 1, int((y1 - y0) * k) - 1)
        d = self.detector.last_die
        if d is not None:
            p.setPen(QPen(QColor(0, 255, 0), 2))
            p.drawEllipse(QPoint(int(d.cx * k), int(d.cy * k)), int(d.r * k), int(d.r * k))
        state = STATE_NAMES.get(self.detector.state, self.detector.state)
        mod = "мод подключён" if self.roll_server.client_connected else "мод не подключён"
        txt = f"{state} · движение {self.detector.motion_fraction * 100:.2f}% · {self.camera.fps:.0f} fps · {mod}"
        p.setPen(QColor(0, 0, 0))
        p.drawText(9, 19, txt)
        p.setPen(QColor(255, 255, 255))
        p.drawText(8, 18, txt)
        p.end()
        self.preview.setPixmap(pm)
        self.preview.img_rect = QRect(
            (size.width() - pm.width()) // 2, (size.height() - pm.height()) // 2, pm.width(), pm.height()
        )

    # ------------------------------------------------------------------ window
    def bring_to_front(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        try:
            ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
        except Exception:
            pass
        self.input.setFocus()

    def _check_spawner(self) -> None:
        h = _k32.OpenProcess(0x00100000, False, self._spawner)  # SYNCHRONIZE
        alive = bool(h) and _k32.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT
        if h:
            _k32.CloseHandle(h)
        if not alive:
            log.info("Game exited, closing")
            self.close()

    def closeEvent(self, e) -> None:
        if self.session and self.session.pending:
            self.session.pending.cancel("app closed")
        self.timer.stop()
        self.roll_server.stop()
        self.events_server.stop()
        self.camera.close()
        super().closeEvent(e)


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
_k32.OpenProcess.restype = ctypes.c_void_p
_k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_k32.WaitForSingleObject.restype = ctypes.c_uint32
_k32.CloseHandle.argtypes = [ctypes.c_void_p]
_k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
_k32.CreateMutexW.restype = ctypes.c_void_p
_instance_mutex = None


def _single_instance() -> bool:
    global _instance_mutex
    _instance_mutex = _k32.CreateMutexW(None, False, "Local\\RealDiceCamSingleton")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="RealDiceCam")
    ap.add_argument("--spawner-pid", type=int)
    args, _ = ap.parse_known_args(argv)

    cfg = Config()
    log_dir = app_dir()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(log_dir / "realdice.log", encoding="utf-8")],
    )
    app = QApplication(sys.argv[:1])
    if not _single_instance():
        QMessageBox.information(None, "Real Dice Cam", "Real Dice Cam уже запущен")
        return 0
    window = MainWindow(cfg, args.spawner_pid)
    window.show()
    QTimer.singleShot(0, window.showNormal)
    return app.exec()
