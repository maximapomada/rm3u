"""Modern PySide6 GUI: Paste -> Process lists -> Check list & preview channels -> Upload via ADB or Generate M3U."""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional


def _reexec_in_venv_if_needed() -> None:
    """Re-launch using the local .venv interpreter when invoked with global Python."""
    if importlib.util.find_spec("PySide6") is not None:
        return
    if os.environ.get("_PASTE_M3U_REEXEC") == "1":
        return
    project_dir = Path(__file__).resolve().parent
    venv_py = project_dir / ".venv" / "Scripts" / "python.exe"
    if not venv_py.is_file():
        venv_py = project_dir / ".venv" / "bin" / "python"
    script_arg = (
        Path(sys.argv[0]).resolve()
        if sys.argv and sys.argv[0] not in ("", "-c", "-m")
        else None
    )
    if venv_py.is_file() and script_arg is not None and script_arg.is_file():
        env = dict(os.environ, _PASTE_M3U_REEXEC="1")
        raise SystemExit(
            subprocess.call([str(venv_py), str(script_arg), *sys.argv[1:]], env=env)
        )


_reexec_in_venv_if_needed()

from PySide6.QtCore import QModelIndex, Qt, QThreadPool, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSplitter,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from adb_uploader import (
    DEFAULT_ADB_PATH,
    DEFAULT_DEVICE_TARGET,
    DEFAULT_REMOTE_PATH,
    AdbUploadResult,
    upload_m3u_content_via_adb,
)
from paste_sh_client import PasteResult, fetch_and_resolve_paste
from player_widgets import (
    MODERN_DARK_QSS,
    ChannelTableModel,
    DetachedPlayerWindow,
    FullscreenVideoWindow,
    InteractiveVideoWidget,
    TaskRunnable,
    deinterlace_video_frame,
)
from reddit_parser import RedditPostInfo, fetch_reddit_posts, is_reddit_url, parse_copied_reddit_text
from url_extractor import extract_target_url
from xtream_m3u import (
    M3UChannel,
    M3UPlaylistResult,
    build_m3u_from_direct_streams,
    describe_m3u_source_url,
    extract_m3u_source_urls,
    find_first_working_m3u,
    is_valid_m3u_playlist,
    normalize_m3u_for_tivimate,
    parse_m3u_channels,
)

_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')

_STRINGS: dict[str, dict[str, str]] = {
    "es": {
        "win_title_adb": "Listas M3U -> TiviMate (mvs_.m3u)",
        "win_title_gen": "Generador de listas M3U",
        "sec_input": "1. Pegar contenido (posts copiados de Reddit, Base64, paste.sh o #EXTM3U)",
        "placeholder_in": "Pega aquí el texto copiado de Reddit (Ctrl+A -> Ctrl+C), un enlace paste.sh, Base64 o #EXTM3U...",
        "btn_paste": "Pegar",
        "btn_clear": "Limpiar",
        "btn_process": "Procesar y ver listas",
        "btn_check": "Comprobar lista",
        "btn_upload": "Subir lista (mvs_.m3u)",
        "btn_generate": "Generar M3U",
        "btn_save": "Guardar .m3u",
        "status_init": "Pega el contenido y pulsa 'Procesar y ver listas'.",
        "sec_lists": "2. Listas encontradas (selecciona una y pulsa 'Comprobar lista')",
        "col_time": "Tiempo",
        "col_title": "Título",
        "col_author": "Autor",
        "col_url": "URL paste.sh",
        "col_num": "#",
        "col_group": "Grupo",
        "col_channel": "Canal",
        "all_groups": "Todos los grupos",
        "sec_channels": "3. Canales de la lista ({n})",
        "sec_channels_filtered": "3. Canales de la lista ({n}/{total})",
        "search_ph": "Buscar canal o categoría...",
        "sec_player": "4. Previsualización interna (doble clic en imagen: pantalla completa)",
        "detached_ph": "Pantalla desacoplada en ventana flotante (siempre visible).",
        "detached_title": "Reproductor M3U (Siempre visible)",
        "detached_suffix": "Reproductor M3U",
        "no_playing": "Sin canal reproduciéndose.",
        "loading_ch": "Cargando: [{group}] {name}",
        "playing_ch": "Reproduciendo: [{group}] {name}",
        "stopped": "Reproducción detenida.",
        "err_stream": "Error en '{name}': {msg}",
        "err_stream_default": "No se pudo abrir el stream (posible 401/offline).",
        "tip_play": "Reproducir canal seleccionado",
        "tip_stop": "Detener reproducción",
        "tip_mute": "Silenciar / Activar sonido",
        "tip_di": "Desentrelazar (elimina líneas horizontales en canales 576i/1080i)",
        "tip_detach": "Desacoplar en ventana flotante siempre visible y redimensionable",
        "tip_attach": "Acoplar pantalla de nuevo a la ventana principal",
        "tip_fs": "Pantalla completa (o doble clic en la imagen)",
        "tip_min": "Minimizar",
        "tip_max": "Maximizar / Restaurar",
        "tip_close": "Acoplar de nuevo",
        "sec_adb": "5. Destino ADB (TiviMate)",
        "lbl_ip": "IP:",
        "lbl_dest": "Destino:",
        "clip_title": "Portapapeles",
        "clip_empty": "No hay texto en el portapapeles.",
        "empty_title": "Contenido vacío",
        "empty_msg": "Pega el texto copiado antes de procesar.",
        "analyzing": "Analizando contenido y buscando listas...",
        "selected_post": "Seleccionada: {time} | {title} — pulsa 'Comprobar lista' para ver sus canales.",
        "direct_m3u_ready": "Lista #EXTM3U cargada ({n} canales). Puedes previsualizar o continuar.",
        "lists_found": "{n} lista(s) encontrada(s). Pulsa 'Comprobar lista' para ver sus canales.",
        "no_sel_title": "Sin selección",
        "no_sel_msg": "Selecciona primero una lista de la tabla 2.",
        "checking": "Comprobando lista '{title}' ({time})...",
        "checked_ok": "Lista comprobada ({time}): {n} canales{acct}. Doble clic en un canal para reproducir.",
        "decrypting": "Descifrando {url}...",
        "probing_n": "Probando hasta {n} cuenta(s) Xtream...",
        "probing_i": "Comprobando cuenta {i}/{n}: {desc}...",
        "err_no_streams": "El paste descifrado no contiene #EXTM3U, streams directos ni enlaces Xtream (get.php).",
        "err_no_channels": "La lista #EXTM3U no contiene canales (#EXTINF) válidos.",
        "uploading": "Subiendo {n} canales a {dev} ({dest})...",
        "checking_and_uploading": "Comprobando y subiendo '{title}' por ADB...",
        "checking_and_generating": "Comprobando '{title}' para generar M3U...",
        "upload_done_status": "{prefix}Subida completada: {n} canales{acct} -> {dest}",
        "upload_done_title": "Subida completada",
        "upload_done_msg": "Lista #EXTM3U ({n} canales) subida y sustituida:\n\nDispositivo: {dev}\nDestino: {dest}{acct}\n\n{out}",
        "acct_line": "\nCuenta: {acct}",
        "save_title": "Guardar archivo M3U",
        "save_filter": "Playlist M3U (*.m3u);;Todos los archivos (*.*)",
        "saved_status": "M3U generado en: {path}",
        "saved_title": "M3U generado",
        "saved_msg": "Archivo M3U generado correctamente ({n} canales):\n{path}",
        "err_title": "Error",
        "browse_adb_title": "Selecciona adb.exe",
        "browse_adb_filter": "adb.exe (adb.exe);;Ejecutables (*.exe);;Todos (*.*)",
        "no_list_title": "Sin lista",
        "no_list_msg": "Procesa primero un texto o selecciona una lista.",
        "pasted_label": "Enlace extraído",
        "direct_time": "directo",
    },
    "en": {
        "win_title_adb": "M3U Lists -> TiviMate (mvs_.m3u)",
        "win_title_gen": "M3U Playlist Generator",
        "sec_input": "1. Paste content (copied Reddit posts, Base64, paste.sh, or #EXTM3U)",
        "placeholder_in": "Paste copied Reddit text (Ctrl+A -> Ctrl+C), a paste.sh link, Base64, or #EXTM3U...",
        "btn_paste": "Paste",
        "btn_clear": "Clear",
        "btn_process": "Process & view lists",
        "btn_check": "Check list",
        "btn_upload": "Upload list (mvs_.m3u)",
        "btn_generate": "Generate M3U",
        "btn_save": "Save .m3u",
        "status_init": "Paste content and click 'Process & view lists'.",
        "sec_lists": "2. Found lists (select one and click 'Check list')",
        "col_time": "Time",
        "col_title": "Title",
        "col_author": "Author",
        "col_url": "paste.sh URL",
        "col_num": "#",
        "col_group": "Group",
        "col_channel": "Channel",
        "all_groups": "All groups",
        "sec_channels": "3. Playlist channels ({n})",
        "sec_channels_filtered": "3. Playlist channels ({n}/{total})",
        "search_ph": "Search channel or category...",
        "sec_player": "4. Internal preview (double click video: fullscreen)",
        "detached_ph": "Screen detached in floating window (always on top).",
        "detached_title": "M3U Player (Always on top)",
        "detached_suffix": "M3U Player",
        "no_playing": "No channel playing.",
        "loading_ch": "Loading: [{group}] {name}",
        "playing_ch": "Playing: [{group}] {name}",
        "stopped": "Playback stopped.",
        "err_stream": "Error on '{name}': {msg}",
        "err_stream_default": "Could not open stream (possible 401/offline).",
        "tip_play": "Play selected channel",
        "tip_stop": "Stop playback",
        "tip_mute": "Mute / Unmute",
        "tip_di": "Deinterlace (removes horizontal combing on 576i/1080i channels)",
        "tip_detach": "Detach into always-on-top resizable floating window",
        "tip_attach": "Re-attach screen to main window",
        "tip_fs": "Fullscreen (or double click video)",
        "tip_min": "Minimize",
        "tip_max": "Maximize / Restore",
        "tip_close": "Re-attach",
        "sec_adb": "5. ADB Target (TiviMate)",
        "lbl_ip": "IP:",
        "lbl_dest": "Target:",
        "clip_title": "Clipboard",
        "clip_empty": "Clipboard has no text.",
        "empty_title": "Empty input",
        "empty_msg": "Paste copied text before processing.",
        "analyzing": "Parsing content and searching for lists...",
        "selected_post": "Selected: {time} | {title} — click 'Check list' to inspect channels.",
        "direct_m3u_ready": "#EXTM3U loaded ({n} channels). You can preview or generate the file.",
        "lists_found": "{n} list(s) found. Click 'Check list' to inspect channels or 'Generate M3U'.",
        "no_sel_title": "No selection",
        "no_sel_msg": "Select a list from table 2 first.",
        "checking": "Checking list '{title}' ({time})...",
        "checked_ok": "List verified ({time}): {n} channels{acct}. Double click a channel to preview.",
        "decrypting": "Decrypting {url}...",
        "probing_n": "Probing up to {n} Xtream account(s)...",
        "probing_i": "Checking account {i}/{n}: {desc}...",
        "err_no_streams": "Decrypted paste has no #EXTM3U, direct streams, or Xtream (get.php) links.",
        "err_no_channels": "The #EXTM3U playlist contains 0 valid (#EXTINF) channels.",
        "uploading": "Uploading {n} channels to {dev} ({dest})...",
        "checking_and_uploading": "Checking and uploading '{title}' via ADB...",
        "checking_and_generating": "Checking '{title}' to generate M3U...",
        "upload_done_status": "{prefix}Upload complete: {n} channels{acct} -> {dest}",
        "upload_done_title": "Upload complete",
        "upload_done_msg": "#EXTM3U playlist ({n} channels) uploaded and replaced:\n\nDevice: {dev}\nTarget: {dest}{acct}\n\n{out}",
        "acct_line": "\nAccount: {acct}",
        "save_title": "Save M3U playlist",
        "save_filter": "M3U Playlist (*.m3u);;All files (*.*)",
        "saved_status": "M3U generated at: {path}",
        "saved_title": "M3U generated",
        "saved_msg": "M3U playlist generated successfully ({n} channels):\n{path}",
        "err_title": "Error",
        "browse_adb_title": "Select adb.exe",
        "browse_adb_filter": "adb.exe (adb.exe);;Executables (*.exe);;All (*.*)",
        "no_list_title": "No list",
        "no_list_msg": "Process text or select a list first.",
        "pasted_label": "Extracted link",
        "direct_time": "direct",
    },
}


def sanitize_filename(name: str) -> str:
    """Make a string safe for Windows filenames."""
    cleaned = _INVALID_FILENAME_CHARS_RE.sub("_", name).strip(" .")
    return cleaned[:100] or "mvs_"


class PasteM3UApp(QMainWindow):
    """Main window supporting Spanish+ADB (`enable_adb=True`) or English+Generate M3U (`enable_adb=False`)."""

    def __init__(self, enable_adb: bool = True, lang: str = "es") -> None:
        super().__init__()
        self._enable_adb = enable_adb
        self._lang = lang if lang in _STRINGS else "es"
        self._t = _STRINGS[self._lang]

        self.setWindowTitle(
            self._t["win_title_adb"] if self._enable_adb else self._t["win_title_gen"]
        )
        self.resize(1220, 820)
        self.setMinimumSize(940, 640)

        self._pool = QThreadPool.globalInstance()
        self._busy = False
        self._active_runnable: Optional[TaskRunnable] = None
        self._entries: list[RedditPostInfo] = []
        self._checked_m3u_text: Optional[str] = None
        self._checked_channels: list[M3UChannel] = []
        self._checked_post: Optional[RedditPostInfo] = None
        self._checked_account_note: str = ""
        self._current_playing_channel: Optional[M3UChannel] = None
        self._detached_window: Optional[DetachedPlayerWindow] = None
        self._fullscreen_window: Optional[FullscreenVideoWindow] = None
        self._deinterlace_enabled = True

        self._setup_player()
        self._build_ui()

    def _setup_player(self) -> None:
        self._audio_output = QAudioOutput(self)
        self._audio_output.setVolume(0.8)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._audio_output)
        self._capture_sink = QVideoSink(self)
        self._capture_sink.videoFrameChanged.connect(self._on_capture_frame)
        self._player.playbackStateChanged.connect(self._on_player_state_changed)
        self._player.errorOccurred.connect(self._on_player_error)

    def _build_ui(self) -> None:
        t = self._t
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        # --- 1. Top Card: Paste Content + Main Buttons ---
        top_card = QFrame()
        top_card.setObjectName("Card")
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(10, 8, 10, 8)
        top_layout.setSpacing(6)

        lbl_in = QLabel(t["sec_input"])
        lbl_in.setObjectName("SectionTitle")
        top_layout.addWidget(lbl_in)

        in_row = QHBoxLayout()
        in_row.setSpacing(6)
        self.input_text = QPlainTextEdit()
        self.input_text.setPlaceholderText(t["placeholder_in"])
        self.input_text.setFixedHeight(54)
        in_row.addWidget(self.input_text, 1)

        clip_col = QVBoxLayout()
        clip_col.setSpacing(4)
        btn_paste = QPushButton(t["btn_paste"])
        btn_paste.setFixedWidth(74)
        btn_paste.clicked.connect(self.on_paste_clipboard)
        btn_clear = QPushButton(t["btn_clear"])
        btn_clear.setFixedWidth(74)
        btn_clear.clicked.connect(self.on_clear)
        clip_col.addWidget(btn_paste)
        clip_col.addWidget(btn_clear)
        in_row.addLayout(clip_col)
        top_layout.addLayout(in_row)

        # Action bar: Process -> Check -> Upload / Generate M3U
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)

        self.btn_process = QPushButton(t["btn_process"])
        self.btn_process.setObjectName("PrimaryBtn")
        self.btn_process.clicked.connect(self.on_process_lists)
        btn_row.addWidget(self.btn_process)

        self.btn_check = QPushButton(t["btn_check"])
        self.btn_check.setObjectName("CheckBtn")
        self.btn_check.setEnabled(False)
        self.btn_check.clicked.connect(self.on_check_list)
        btn_row.addWidget(self.btn_check)

        if self._enable_adb:
            self.btn_upload = QPushButton(t["btn_upload"])
            self.btn_upload.setObjectName("UploadBtn")
            self.btn_upload.setEnabled(False)
            self.btn_upload.clicked.connect(self.on_upload_selected)
            btn_row.addWidget(self.btn_upload)

            self.btn_save = QPushButton(t["btn_save"])
            self.btn_save.setEnabled(False)
            self.btn_save.clicked.connect(self.on_save_local)
            btn_row.addWidget(self.btn_save)
        else:
            self.btn_generate = QPushButton(t["btn_generate"])
            self.btn_generate.setObjectName("UploadBtn")
            self.btn_generate.setEnabled(False)
            self.btn_generate.clicked.connect(self.on_generate_m3u)
            btn_row.addWidget(self.btn_generate)
            # Aliases kept internal-safe when ADB disabled
            self.btn_upload = self.btn_generate
            self.btn_save = self.btn_generate

        btn_row.addStretch(1)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(160)
        self.progress.setVisible(False)
        btn_row.addWidget(self.progress)
        top_layout.addLayout(btn_row)

        self.status_label = QLabel(t["status_init"])
        self.status_label.setObjectName("StatusBadge")
        top_layout.addWidget(self.status_label)

        outer.addWidget(top_card)

        # --- 2. Main Split Area ---
        splitter = QSplitter(Qt.Horizontal)

        left_pane = QWidget()
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 6, 0)
        left_layout.setSpacing(10)

        posts_card = QFrame()
        posts_card.setObjectName("Card")
        posts_layout = QVBoxLayout(posts_card)
        posts_layout.setContentsMargins(10, 10, 10, 10)
        posts_layout.setSpacing(6)

        lbl_posts = QLabel(t["sec_lists"])
        lbl_posts.setObjectName("SectionTitle")
        posts_layout.addWidget(lbl_posts)

        self.posts_table = QTableWidget(0, 4)
        self.posts_table.setHorizontalHeaderLabels(
            [t["col_time"], t["col_title"], t["col_author"], t["col_url"]]
        )
        self.posts_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.posts_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.posts_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.posts_table.setAlternatingRowColors(True)
        self.posts_table.verticalHeader().setVisible(False)
        self.posts_table.verticalHeader().setDefaultSectionSize(22)
        self.posts_table.setFixedHeight(140)
        hdr = self.posts_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        self.posts_table.itemSelectionChanged.connect(self.on_post_selection_changed)
        self.posts_table.cellDoubleClicked.connect(lambda _r, _c: self.on_check_list())
        posts_layout.addWidget(self.posts_table)
        left_layout.addWidget(posts_card)

        ch_card = QFrame()
        ch_card.setObjectName("Card")
        ch_layout = QVBoxLayout(ch_card)
        ch_layout.setContentsMargins(10, 10, 10, 10)
        ch_layout.setSpacing(6)

        ch_top = QHBoxLayout()
        self.lbl_channels_title = QLabel(t["sec_channels"].format(n=0))
        self.lbl_channels_title.setObjectName("SectionTitle")
        ch_top.addWidget(self.lbl_channels_title)
        ch_top.addStretch(1)
        self.lbl_account_info = QLabel("")
        self.lbl_account_info.setObjectName("MutedLabel")
        ch_top.addWidget(self.lbl_account_info)
        ch_layout.addLayout(ch_top)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.group_combo = QComboBox()
        self.group_combo.addItem(t["all_groups"])
        self.group_combo.setMinimumWidth(180)
        self.group_combo.currentTextChanged.connect(self._apply_channel_filter)
        filter_row.addWidget(self.group_combo)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(t["search_ph"])
        self.search_edit.textChanged.connect(self._apply_channel_filter)
        filter_row.addWidget(self.search_edit, 1)
        ch_layout.addLayout(filter_row)

        self.channel_model = ChannelTableModel(
            headers=(t["col_num"], t["col_group"], t["col_channel"]),
            all_groups_label=t["all_groups"],
        )
        self.channel_table = QTableView()
        self.channel_table.setModel(self.channel_model)
        self.channel_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.channel_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.channel_table.setAlternatingRowColors(True)
        self.channel_table.verticalHeader().setVisible(False)
        self.channel_table.verticalHeader().setDefaultSectionSize(22)
        ch_hdr = self.channel_table.horizontalHeader()
        ch_hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        ch_hdr.setSectionResizeMode(1, QHeaderView.Interactive)
        ch_hdr.resizeSection(1, 175)
        ch_hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        self.channel_table.doubleClicked.connect(self.on_channel_double_clicked)
        ch_layout.addWidget(self.channel_table, 1)

        left_layout.addWidget(ch_card, 1)
        splitter.addWidget(left_pane)

        # Right Pane: Internal Video Player (+ Optional ADB Card)
        right_pane = QWidget()
        right_layout = QVBoxLayout(right_pane)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(10)

        player_card = QFrame()
        player_card.setObjectName("Card")
        self._player_layout = QVBoxLayout(player_card)
        self._player_layout.setContentsMargins(10, 8, 10, 8)
        self._player_layout.setSpacing(6)

        lbl_player = QLabel(t["sec_player"])
        lbl_player.setObjectName("SectionTitle")
        self._player_layout.addWidget(lbl_player)

        self.video_widget = InteractiveVideoWidget()
        self.video_widget.setMinimumHeight(240)
        self.video_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.video_widget.doubleClicked.connect(self.on_toggle_fullscreen)
        self.video_widget.escapePressed.connect(self._exit_fullscreen)
        self._apply_deinterlace_mode()
        self._player_layout.addWidget(self.video_widget, 1)

        self._video_placeholder = QLabel(t["detached_ph"])
        self._video_placeholder.setObjectName("MutedLabel")
        self._video_placeholder.setAlignment(Qt.AlignCenter)
        self._video_placeholder.setMinimumHeight(290)
        self._video_placeholder.setStyleSheet(
            "background-color: #0b0f17; border: 1px dashed #2b323d; border-radius: 6px;"
        )
        self._video_placeholder.setVisible(False)
        self._player_layout.addWidget(self._video_placeholder, 1)

        self.now_playing_label = QLabel(t["no_playing"])
        self.now_playing_label.setObjectName("MutedLabel")
        self._player_layout.addWidget(self.now_playing_label)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(4)
        self.btn_play_selected = QPushButton("▶")
        self.btn_play_selected.setObjectName("PrimaryBtn")
        self.btn_play_selected.setFixedWidth(32)
        self.btn_play_selected.setToolTip(t["tip_play"])
        self.btn_play_selected.setEnabled(False)
        self.btn_play_selected.clicked.connect(self.on_play_selected_channel)
        ctrl_row.addWidget(self.btn_play_selected)

        self.btn_stop = QPushButton("■")
        self.btn_stop.setFixedWidth(32)
        self.btn_stop.setToolTip(t["tip_stop"])
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.on_stop_player)
        ctrl_row.addWidget(self.btn_stop)

        self.btn_mute = QPushButton("🔊")
        self.btn_mute.setFixedWidth(32)
        self.btn_mute.setCheckable(True)
        self.btn_mute.setToolTip(t["tip_mute"])
        self.btn_mute.toggled.connect(self.on_toggle_mute)
        ctrl_row.addWidget(self.btn_mute)

        self.btn_deinterlace = QPushButton("DI")
        self.btn_deinterlace.setFixedWidth(32)
        self.btn_deinterlace.setCheckable(True)
        self.btn_deinterlace.setChecked(True)
        self.btn_deinterlace.setToolTip(t["tip_di"])
        self.btn_deinterlace.toggled.connect(self.on_toggle_deinterlace)
        ctrl_row.addWidget(self.btn_deinterlace)

        self.btn_detach = QPushButton("⧉")
        self.btn_detach.setFixedWidth(32)
        self.btn_detach.setCheckable(True)
        self.btn_detach.setToolTip(t["tip_detach"])
        self.btn_detach.toggled.connect(self.on_toggle_detach)
        ctrl_row.addWidget(self.btn_detach)

        self.btn_fullscreen = QPushButton("⛶")
        self.btn_fullscreen.setFixedWidth(32)
        self.btn_fullscreen.setToolTip(t["tip_fs"])
        self.btn_fullscreen.clicked.connect(self.on_toggle_fullscreen)
        ctrl_row.addWidget(self.btn_fullscreen)

        ctrl_row.addStretch(1)
        ctrl_row.addWidget(QLabel("🔊"))
        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setFixedWidth(85)
        self.volume_slider.valueChanged.connect(lambda v: self._audio_output.setVolume(v / 100.0))
        ctrl_row.addWidget(self.volume_slider)
        self._player_layout.addLayout(ctrl_row)

        right_layout.addWidget(player_card, 1)

        if self._enable_adb:
            adb_card = QFrame()
            adb_card.setObjectName("Card")
            adb_layout = QVBoxLayout(adb_card)
            adb_layout.setContentsMargins(10, 10, 10, 10)
            adb_layout.setSpacing(6)

            lbl_adb = QLabel(t["sec_adb"])
            lbl_adb.setObjectName("SectionTitle")
            adb_layout.addWidget(lbl_adb)

            row_dev = QHBoxLayout()
            row_dev.setSpacing(6)
            row_dev.addWidget(QLabel(t["lbl_ip"]))
            self.adb_device_edit = QLineEdit(DEFAULT_DEVICE_TARGET)
            self.adb_device_edit.setMaximumWidth(155)
            row_dev.addWidget(self.adb_device_edit)
            row_dev.addWidget(QLabel(t["lbl_dest"]))
            self.adb_remote_edit = QLineEdit(DEFAULT_REMOTE_PATH)
            row_dev.addWidget(self.adb_remote_edit, 1)
            adb_layout.addLayout(row_dev)

            row_exe = QHBoxLayout()
            row_exe.setSpacing(6)
            row_exe.addWidget(QLabel("adb.exe:"))
            self.adb_path_edit = QLineEdit(DEFAULT_ADB_PATH)
            row_exe.addWidget(self.adb_path_edit, 1)
            btn_adb_browse = QPushButton("...")
            btn_adb_browse.setFixedWidth(36)
            btn_adb_browse.clicked.connect(self.on_browse_adb)
            row_exe.addWidget(btn_adb_browse)
            adb_layout.addLayout(row_exe)

            right_layout.addWidget(adb_card)

        splitter.addWidget(right_pane)
        splitter.setSizes([660, 520])

        outer.addWidget(splitter, 1)

    # --- Helpers ---

    def _get_input_text(self) -> str:
        return self.input_text.toPlainText().strip()

    def _set_busy(self, busy: bool, message: Optional[str] = None) -> None:
        self._busy = busy
        self.btn_process.setEnabled(not busy)
        if busy:
            self.btn_check.setEnabled(False)
            self.btn_upload.setEnabled(False)
            self.btn_save.setEnabled(False)
            self.progress.setRange(0, 0)
            self.progress.setVisible(True)
        else:
            self.progress.setVisible(False)
            has_post = self._selected_post_index() is not None
            has_m3u = self._checked_m3u_text is not None
            self.btn_check.setEnabled(has_post)
            self.btn_upload.setEnabled(has_post or has_m3u)
            if self._enable_adb:
                self.btn_save.setEnabled(has_m3u)
            self.btn_play_selected.setEnabled(bool(self._checked_channels))
        if message is not None:
            self.status_label.setText(message)

    def _run_async(self, fn: Any, on_ok: Any) -> None:
        runnable = TaskRunnable(fn)
        self._active_runnable = runnable
        runnable.signals.progress.connect(self.status_label.setText)
        runnable.signals.finished.connect(on_ok)
        runnable.signals.error.connect(self._on_worker_error)
        self._pool.start(runnable)

    def _selected_post_index(self) -> Optional[int]:
        rows = self.posts_table.selectionModel().selectedRows()
        if not rows:
            return None
        row = rows[0].row()
        return row if 0 <= row < len(self._entries) else None

    def _clear_channels(self) -> None:
        t = self._t
        self._checked_m3u_text = None
        self._checked_channels = []
        self._checked_post = None
        self._checked_account_note = ""
        self.channel_model.set_channels([])
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        self.group_combo.addItem(t["all_groups"])
        self.group_combo.blockSignals(False)
        self.search_edit.clear()
        self.lbl_channels_title.setText(t["sec_channels"].format(n=0))
        self.lbl_account_info.setText("")
        self.btn_play_selected.setEnabled(False)

    # --- Input & Process ---

    def on_paste_clipboard(self) -> None:
        clip = QApplication.clipboard().text().strip()
        if not clip:
            QMessageBox.information(self, self._t["clip_title"], self._t["clip_empty"])
            return
        self.input_text.setPlainText(clip)

    def on_clear(self) -> None:
        self.on_stop_player()
        self.input_text.clear()
        self.posts_table.setRowCount(0)
        self._entries = []
        self._clear_channels()
        self._set_busy(False, self._t["status_init"])

    def on_browse_adb(self) -> None:
        if not self._enable_adb:
            return
        selected, _ = QFileDialog.getOpenFileName(
            self, self._t["browse_adb_title"], "", self._t["browse_adb_filter"]
        )
        if selected:
            self.adb_path_edit.setText(selected)

    def on_post_selection_changed(self) -> None:
        if self._busy:
            return
        idx = self._selected_post_index()
        has_post = idx is not None
        self.btn_check.setEnabled(has_post)
        self.btn_upload.setEnabled(has_post or self._checked_m3u_text is not None)
        if idx is not None:
            p = self._entries[idx]
            self.status_label.setText(
                self._t["selected_post"].format(time=p.time_ago, title=p.title)
            )

    def on_process_lists(self) -> None:
        if self._busy:
            return
        content = self._get_input_text()
        if not content:
            QMessageBox.warning(self, self._t["empty_title"], self._t["empty_msg"])
            return

        self.on_stop_player()
        self.posts_table.setRowCount(0)
        self._entries = []
        self._clear_channels()
        self._set_busy(True, self._t["analyzing"])
        t = self._t
        lang = self._lang

        def work(_emit: Any) -> tuple[str, Any]:
            if is_valid_m3u_playlist(content):
                normalized = normalize_m3u_for_tivimate(content)
                channels = parse_m3u_channels(normalized)
                if not channels:
                    raise ValueError(t["err_no_channels"])
                return ("direct_m3u", (normalized, channels))

            is_single_url = "\n" not in content and content.lower().startswith(("http://", "https://"))
            if is_single_url and is_reddit_url(content):
                return ("posts", fetch_reddit_posts(content))

            if not is_single_url:
                copied_posts = parse_copied_reddit_text(content, lang=lang)
                if copied_posts:
                    return ("posts", copied_posts)

            extracted = extract_target_url(content)
            if extracted.decoded_text_content is not None:
                normalized = normalize_m3u_for_tivimate(extracted.decoded_text_content)
                channels = parse_m3u_channels(normalized)
                return ("direct_m3u", (normalized, channels))

            single_post = RedditPostInfo(
                title=t["pasted_label"],
                author="-",
                flair="",
                time_ago=t["direct_time"],
                created_utc=None,
                permalink="",
                extracted_url=extracted,
            )
            return ("posts", [single_post])

        self._run_async(work, self._on_process_finished)

    def _on_process_finished(self, payload: tuple[str, Any]) -> None:
        kind, data = payload
        if kind == "direct_m3u":
            m3u_text, channels = data
            self._load_checked_playlist(None, m3u_text, channels, "")
            self._set_busy(
                False,
                self._t["direct_m3u_ready"].format(n=len(channels)),
            )
            return

        posts: list[RedditPostInfo] = data
        self._entries = posts
        self.posts_table.setRowCount(len(posts))
        for row, post in enumerate(posts):
            author = f"u/{post.author}" if post.author not in ("desconocido", "unknown", "-") else "-"
            self.posts_table.setItem(row, 0, QTableWidgetItem(post.time_ago))
            self.posts_table.setItem(row, 1, QTableWidgetItem(post.title))
            self.posts_table.setItem(row, 2, QTableWidgetItem(author))
            self.posts_table.setItem(row, 3, QTableWidgetItem(post.extracted_url.target_url))
        if posts:
            self.posts_table.selectRow(0)
        self._set_busy(
            False,
            self._t["lists_found"].format(n=len(posts)),
        )

    # --- Check List & Load Channels ---

    def _resolve_post_to_playlist(
        self, post: RedditPostInfo, emit: Any
    ) -> tuple[RedditPostInfo, str, list[M3UChannel], str]:
        t = self._t
        emit(t["decrypting"].format(url=post.extracted_url.target_url))
        paste: PasteResult = fetch_and_resolve_paste(post.extracted_url.target_url)
        account_note = ""

        if is_valid_m3u_playlist(paste.content):
            m3u_text = normalize_m3u_for_tivimate(paste.content)
        else:
            direct = build_m3u_from_direct_streams(paste.content)
            if direct is not None:
                m3u_text = direct.content
            else:
                urls = extract_m3u_source_urls(
                    paste.content, prefer_m3u_plus=True, dedupe_accounts=True
                )
                if not urls:
                    raise ValueError(t["err_no_streams"])
                emit(t["probing_n"].format(n=min(len(urls), 60)))
                m3u_res: M3UPlaylistResult = find_first_working_m3u(
                    urls,
                    max_attempts=60,
                    on_attempt=lambda i, n, u: emit(
                        t["probing_i"].format(i=i, n=n, desc=describe_m3u_source_url(u))
                    ),
                )
                m3u_text = m3u_res.content
                if m3u_res.account_info is not None:
                    account_note = m3u_res.account_info.format_summary(lang=self._lang)

        channels = parse_m3u_channels(m3u_text)
        if not channels:
            raise ValueError(t["err_no_channels"])
        return post, m3u_text, channels, account_note

    def on_check_list(self) -> None:
        if self._busy:
            return
        idx = self._selected_post_index()
        if idx is None:
            QMessageBox.information(self, self._t["no_sel_title"], self._t["no_sel_msg"])
            return

        self.on_stop_player()
        post = self._entries[idx]
        self._set_busy(True, self._t["checking"].format(title=post.title, time=post.time_ago))

        def work(emit: Any) -> tuple[RedditPostInfo, str, list[M3UChannel], str]:
            return self._resolve_post_to_playlist(post, emit)

        self._run_async(work, self._on_check_finished)

    def _on_check_finished(
        self, payload: tuple[RedditPostInfo, str, list[M3UChannel], str]
    ) -> None:
        post, m3u_text, channels, account_note = payload
        self._load_checked_playlist(post, m3u_text, channels, account_note)
        acct_msg = f" | {account_note}" if account_note else ""
        self._set_busy(
            False,
            self._t["checked_ok"].format(time=post.time_ago, n=len(channels), acct=acct_msg),
        )

    def _load_checked_playlist(
        self,
        post: Optional[RedditPostInfo],
        m3u_text: str,
        channels: list[M3UChannel],
        account_note: str,
    ) -> None:
        self._checked_post = post
        self._checked_m3u_text = m3u_text
        self._checked_channels = channels
        self._checked_account_note = account_note

        self.channel_model.set_channels(channels)
        groups = sorted({ch.group for ch in channels})
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        self.group_combo.addItem(self._t["all_groups"])
        self.group_combo.addItems(groups)
        self.group_combo.blockSignals(False)
        self.search_edit.clear()

        self.lbl_channels_title.setText(self._t["sec_channels"].format(n=len(channels)))
        self.lbl_account_info.setText(account_note)
        if channels:
            self.channel_table.selectRow(0)
            self.btn_play_selected.setEnabled(True)

    def _apply_channel_filter(self) -> None:
        count = self.channel_model.apply_filter(
            self.group_combo.currentText(),
            self.search_edit.text(),
        )
        total = len(self._checked_channels)
        if count == total:
            self.lbl_channels_title.setText(self._t["sec_channels"].format(n=total))
        else:
            self.lbl_channels_title.setText(
                self._t["sec_channels_filtered"].format(n=count, total=total)
            )

    # --- Internal Media Player ---

    def on_channel_double_clicked(self, index: QModelIndex) -> None:
        ch = self.channel_model.channel_at(index.row())
        if ch is not None:
            self._play_channel(ch)

    def on_play_selected_channel(self) -> None:
        rows = self.channel_table.selectionModel().selectedRows()
        if not rows:
            return
        ch = self.channel_model.channel_at(rows[0].row())
        if ch is not None:
            self._play_channel(ch)

    def _play_channel(self, ch: M3UChannel) -> None:
        self._current_playing_channel = ch
        self._player.stop()
        self._player.setSource(QUrl(ch.url))
        self._player.play()
        self.btn_stop.setEnabled(True)
        self.now_playing_label.setText(
            self._t["loading_ch"].format(group=ch.group, name=ch.name)
        )
        if self._detached_window is not None:
            self._detached_window.setWindowTitle(f"{ch.name} — {self._t['detached_suffix']}")

    def on_stop_player(self) -> None:
        self._player.stop()
        self._player.setSource(QUrl())
        self._current_playing_channel = None
        self.btn_stop.setEnabled(False)
        self.now_playing_label.setText(self._t["stopped"])
        if self._detached_window is not None:
            self._detached_window.setWindowTitle(self._t["detached_title"])

    def on_toggle_mute(self, checked: bool) -> None:
        self._audio_output.setMuted(checked)
        self.btn_mute.setText("🔇" if checked else "🔊")

    def on_toggle_deinterlace(self, enabled: bool) -> None:
        self._deinterlace_enabled = enabled
        self._apply_deinterlace_mode()

    def _apply_deinterlace_mode(self) -> None:
        if self._deinterlace_enabled:
            self._player.setVideoSink(self._capture_sink)
        else:
            self._player.setVideoSink(self.video_widget.videoSink())

    def _on_capture_frame(self, frame: QVideoFrame) -> None:
        if not frame.isValid():
            return
        processed = deinterlace_video_frame(frame) if self._deinterlace_enabled else frame
        self.video_widget.videoSink().setVideoFrame(processed)

    def on_toggle_fullscreen(self) -> None:
        if self._fullscreen_window is not None:
            self._exit_fullscreen()
        else:
            self._enter_fullscreen()

    def _enter_fullscreen(self) -> None:
        if self._fullscreen_window is not None:
            return
        if self._detached_window is not None:
            self._detached_window.layout().removeWidget(self.video_widget)
            self._detached_window.hide()
        else:
            self._player_layout.removeWidget(self.video_widget)
            self._video_placeholder.setVisible(True)

        fs = FullscreenVideoWindow()
        fs.closed.connect(self._on_fullscreen_window_closed)
        self._fullscreen_window = fs
        self.video_widget.setMinimumSize(0, 0)
        self.video_widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.video_widget.set_fullscreen_flag(True)
        fs.layout().addWidget(self.video_widget)
        self.video_widget.show()
        fs.showFullScreen()
        self.video_widget.setFocus()

    def _exit_fullscreen(self) -> None:
        if self._fullscreen_window is None:
            return
        fs = self._fullscreen_window
        self._fullscreen_window = None
        fs.layout().removeWidget(self.video_widget)
        fs.hide()
        fs.deleteLater()
        self.video_widget.set_fullscreen_flag(False)
        self._place_video_in_active_container()

    def _on_fullscreen_window_closed(self) -> None:
        if self._fullscreen_window is not None:
            self._fullscreen_window = None
            self.video_widget.set_fullscreen_flag(False)
            self._place_video_in_active_container()

    def _place_video_in_active_container(self) -> None:
        if self._detached_window is not None:
            self.video_widget.setMinimumSize(0, 0)
            self.video_widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
            self._detached_window.layout().addWidget(self.video_widget)
            self.video_widget.show()
            self._detached_window.show()
            self._detached_window.raise_()
        else:
            self._video_placeholder.setVisible(False)
            self.video_widget.setMinimumHeight(240)
            self.video_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            self._player_layout.insertWidget(1, self.video_widget, 1)
            self.video_widget.show()

    def on_toggle_detach(self, detach: bool) -> None:
        if detach:
            self._exit_fullscreen()
            if self._detached_window is None:
                win = DetachedPlayerWindow(
                    title=self._t["detached_title"],
                    tip_min=self._t["tip_min"],
                    tip_max=self._t["tip_max"],
                    tip_close=self._t["tip_close"],
                )
                win.closed.connect(self._on_detached_window_closed)
                self._detached_window = win

            self._player_layout.removeWidget(self.video_widget)
            self._video_placeholder.setVisible(True)
            self.video_widget.setMinimumSize(0, 0)
            self.video_widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
            self._detached_window.layout().addWidget(self.video_widget)
            if self._current_playing_channel is not None:
                self._detached_window.setWindowTitle(
                    f"{self._current_playing_channel.name} — {self._t['detached_suffix']}"
                )
            self.video_widget.show()
            self._detached_window.show()
            self._detached_window.raise_()
            self.btn_detach.setToolTip(self._t["tip_attach"])
        else:
            self._reattach_video_widget()

    def _on_detached_window_closed(self) -> None:
        self._reattach_video_widget()

    def _reattach_video_widget(self) -> None:
        self._exit_fullscreen()
        if self._detached_window is not None:
            win = self._detached_window
            self._detached_window = None
            win.layout().removeWidget(self.video_widget)
            win.hide()
            win.deleteLater()

        self._video_placeholder.setVisible(False)
        self.video_widget.setMinimumHeight(240)
        self.video_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._player_layout.insertWidget(1, self.video_widget, 1)
        self.video_widget.show()
        self.btn_detach.blockSignals(True)
        self.btn_detach.setChecked(False)
        self.btn_detach.setToolTip(self._t["tip_detach"])
        self.btn_detach.blockSignals(False)

    def _on_player_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        ch = self._current_playing_channel
        if ch is None:
            return
        if state == QMediaPlayer.PlayingState:
            self.now_playing_label.setText(
                self._t["playing_ch"].format(group=ch.group, name=ch.name)
            )
        elif state == QMediaPlayer.StoppedState and self._player.source().isEmpty():
            self.now_playing_label.setText(self._t["stopped"])

    def _on_player_error(self, _error: QMediaPlayer.Error, error_string: str) -> None:
        ch = self._current_playing_channel
        name = ch.name if ch else "channel"
        msg = error_string or self._t["err_stream_default"]
        self.now_playing_label.setText(self._t["err_stream"].format(name=name, msg=msg))

    # --- Upload via ADB or Generate M3U ---

    def on_generate_m3u(self) -> None:
        if self._busy:
            return
        idx = self._selected_post_index()
        selected_post = self._entries[idx] if idx is not None else None

        if self._checked_m3u_text is not None and (
            selected_post is None or selected_post == self._checked_post
        ):
            self.on_save_local(show_popup=True)
            return

        if selected_post is None:
            QMessageBox.warning(self, self._t["no_list_title"], self._t["no_list_msg"])
            return

        self._set_busy(True, self._t["checking_and_generating"].format(title=selected_post.title))

        def work_gen(emit: Any) -> tuple[RedditPostInfo, str, list[M3UChannel], str]:
            return self._resolve_post_to_playlist(selected_post, emit)

        self._run_async(work_gen, self._on_generate_resolved)

    def _on_generate_resolved(
        self, payload: tuple[RedditPostInfo, str, list[M3UChannel], str]
    ) -> None:
        post, m3u_text, channels, account_note = payload
        self._load_checked_playlist(post, m3u_text, channels, account_note)
        acct_msg = f" | {account_note}" if account_note else ""
        self._set_busy(
            False,
            self._t["checked_ok"].format(time=post.time_ago, n=len(channels), acct=acct_msg),
        )
        self.on_save_local(show_popup=True)

    def on_upload_selected(self) -> None:
        if self._busy or not self._enable_adb:
            return

        self.on_stop_player()

        adb_path = self.adb_path_edit.text().strip()
        device = self.adb_device_edit.text().strip()
        remote_path = self.adb_remote_edit.text().strip()

        idx = self._selected_post_index()
        selected_post = self._entries[idx] if idx is not None else None

        if self._checked_m3u_text is not None and (
            selected_post is None or selected_post == self._checked_post
        ):
            m3u_text = self._checked_m3u_text
            channels = self._checked_channels
            acct_note = self._checked_account_note
            self._set_busy(
                True,
                self._t["uploading"].format(n=len(channels), dev=device, dest=remote_path),
            )

            def work_adb(_emit: Any) -> tuple[Optional[RedditPostInfo], str, list[M3UChannel], str, AdbUploadResult]:
                adb_res = upload_m3u_content_via_adb(
                    m3u_content=m3u_text,
                    adb_path=adb_path,
                    device=device,
                    remote_path=remote_path,
                )
                return selected_post, m3u_text, channels, acct_note, adb_res

            self._run_async(work_adb, self._on_upload_finished)
            return

        if selected_post is None:
            QMessageBox.warning(self, self._t["no_list_title"], self._t["no_list_msg"])
            return

        self._set_busy(True, self._t["checking_and_uploading"].format(title=selected_post.title))

        def work_full(emit: Any) -> tuple[Optional[RedditPostInfo], str, list[M3UChannel], str, AdbUploadResult]:
            post, m3u_text, channels, acct_note = self._resolve_post_to_playlist(selected_post, emit)
            emit(self._t["uploading"].format(n=len(channels), dev=device, dest=remote_path))
            adb_res = upload_m3u_content_via_adb(
                m3u_content=m3u_text,
                adb_path=adb_path,
                device=device,
                remote_path=remote_path,
            )
            return post, m3u_text, channels, acct_note, adb_res

        self._run_async(work_full, self._on_upload_finished)

    def _on_upload_finished(
        self,
        payload: tuple[Optional[RedditPostInfo], str, list[M3UChannel], str, AdbUploadResult],
    ) -> None:
        post, m3u_text, channels, acct_note, adb_res = payload
        if self._checked_m3u_text != m3u_text:
            self._load_checked_playlist(post, m3u_text, channels, acct_note)

        prefix = f"{post.time_ago} | " if post is not None else ""
        acct_suffix = f" ({acct_note})" if acct_note else ""
        self._set_busy(
            False,
            self._t["upload_done_status"].format(
                prefix=prefix, n=len(channels), acct=acct_suffix, dest=adb_res.remote_path
            ),
        )
        acct_line = self._t["acct_line"].format(acct=acct_note) if acct_note else ""
        QMessageBox.information(
            self,
            self._t["upload_done_title"],
            self._t["upload_done_msg"].format(
                n=len(channels),
                dev=adb_res.device,
                dest=adb_res.remote_path,
                acct=acct_line,
                out=adb_res.push_output,
            ),
        )

    def on_save_local(self, show_popup: bool = False) -> None:
        if self._checked_m3u_text is None:
            return
        downloads_dir = Path.home() / "Downloads"
        initial_dir = str(downloads_dir if downloads_dir.is_dir() else Path.cwd())
        suggested = "mvs_.m3u" if self._enable_adb else "playlist.m3u"
        if self._checked_post is not None:
            suggested = (
                f"{sanitize_filename(f'{self._checked_post.time_ago} - {self._checked_post.title}')}.m3u"
            )
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            self._t["save_title"],
            str(Path(initial_dir) / suggested),
            self._t["save_filter"],
        )
        if not file_path:
            return
        Path(file_path).write_text(self._checked_m3u_text, encoding="utf-8", newline="\n")
        self.status_label.setText(self._t["saved_status"].format(path=file_path))
        if show_popup:
            QMessageBox.information(
                self,
                self._t["saved_title"],
                self._t["saved_msg"].format(n=len(self._checked_channels), path=file_path),
            )

    def _on_worker_error(self, message: str) -> None:
        self._set_busy(False, f"{self._t['err_title']}: {message}")
        QMessageBox.critical(self, self._t["err_title"], message)

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        self.on_stop_player()
        self._reattach_video_widget()
        super().closeEvent(event)


def run_gui(enable_adb: bool = True, lang: str = "es") -> None:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(MODERN_DARK_QSS)
    win = PasteM3UApp(enable_adb=enable_adb, lang=lang)
    win.show()
    sys.exit(app.exec())


def main() -> None:
    run_gui(enable_adb=True, lang="es")


if __name__ == "__main__":
    main()
