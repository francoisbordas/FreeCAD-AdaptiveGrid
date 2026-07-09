"""AdaptiveGrid — grille Coin3D (une GridInstance par vue 3D).

Graphe de scène :
    SoSwitch (visible/caché)
    └── SoSkipBoundingGroup      (la grille ne gonfle pas la bbox de la vue)
        ├── SoPickStyle UNPICKABLE
        ├── SoTransform (z = -0.05, anti z-fighting)
        ├── lignes mineures / lignes majeures (1 sur 10)
        └── axes X (rouge) / Y (vert)

Mise à jour : SoNodeSensor sur la caméra → débounce 100 ms → update() :
espacement sur l'échelle 1-2-5-10 (seuil 15 px à l'écran, comme le Sketcher),
étendue = max(50 mm, 1.2 × empreinte XY), rebuild seulement si ça change.
"""

import math

import FreeCAD as App
from pivy import coin
from PySide import QtCore, QtWidgets

from AdaptiveGridCore import _safe

LABEL_MARGIN = 12          # marge de l'overlay par rapport au coin bas-droit (px)
LABEL_STYLE = (
    "QLabel {"
    " background-color: rgba(40, 40, 40, 170);"
    " color: white;"
    " border-radius: 5px;"
    " padding: 3px 10px;"
    " font-size: 11px;"
    "}"
)


def _format_spacing(mm):
    if mm is None:
        return ""
    if mm >= 1000.0:
        return "%g m" % (mm / 1000.0)
    return "%g mm" % mm


class _ResizeFilter(QtCore.QObject):
    """Repositionne le label overlay quand le viewport change de taille."""

    def __init__(self, instance, parent=None):
        super(_ResizeFilter, self).__init__(parent)
        self._instance = instance

    def eventFilter(self, obj, event):
        try:
            if event.type() == QtCore.QEvent.Resize:
                self._instance._place_label()
        except Exception:
            pass
        return False

LADDER = [0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0,
          20.0, 50.0, 100.0, 200.0, 500.0, 1000.0]
PIXEL_THRESHOLD = 15.0     # taille écran minimale d'un carreau (px)
MIN_HALF_EXTENT = 50.0     # grille d'au moins 100×100 mm
MARGIN = 1.2               # grille 20 % plus grande que la pièce
MAX_LINES = 1000           # plafond de lignes par direction

COLOR_MINOR = (0.5, 0.5, 0.5)
COLOR_MAJOR = (0.5, 0.5, 0.5)
COLOR_X = (0.8, 0.25, 0.25)
COLOR_Y = (0.2, 0.65, 0.2)


class GridInstance(object):

    def __init__(self, manager, view, doc_name, view_widget=None):
        self.manager = manager
        self.view = view
        self.doc_name = doc_name
        self.spacing = None
        self.half_extent = None
        self._built_key = None
        self.detached = False

        self.label = None
        self._resize_filter = None
        self._view_widget = view_widget
        if view_widget is not None:
            try:
                self._build_label(view_widget)
            except Exception:
                self.label = None    # overlay facultatif : jamais bloquant

        self._build_scene()
        self._sg = view.getSceneGraph()
        self._sg.addChild(self.switch)

        self.camera = view.getCameraNode()
        self.sensor = coin.SoNodeSensor(self._on_camera, None)
        if self.camera is not None:
            self.sensor.attach(self.camera)

        self.timer = QtCore.QTimer()
        self.timer.setSingleShot(True)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._on_timer)

    # ---------------------------------------------------------- scène Coin3D

    def _build_scene(self):
        self.switch = coin.SoSwitch()
        self.switch.whichChild = -1

        root = coin.SoType.fromName("SoSkipBoundingGroup").createInstance()
        if root is None:                      # secours si le type manque
            root = coin.SoSeparator()

        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        root.addChild(pick)

        transform = coin.SoTransform()
        transform.translation.setValue(0, 0, -0.05)
        root.addChild(transform)

        # Lignes mineures
        style_minor = coin.SoDrawStyle()
        style_minor.lineWidth = 1
        mat_minor = coin.SoMaterial()
        mat_minor.diffuseColor.setValue(*COLOR_MINOR)
        mat_minor.transparency.setValue(0.7)
        self.coords_minor = coin.SoCoordinate3()
        self.lines_minor = coin.SoLineSet()
        for node in (style_minor, mat_minor,
                     self.coords_minor, self.lines_minor):
            root.addChild(node)

        # Lignes majeures (1 sur 10)
        style_major = coin.SoDrawStyle()
        style_major.lineWidth = 1
        mat_major = coin.SoMaterial()
        mat_major.diffuseColor.setValue(*COLOR_MAJOR)
        mat_major.transparency.setValue(0.35)
        self.coords_major = coin.SoCoordinate3()
        self.lines_major = coin.SoLineSet()
        for node in (style_major, mat_major,
                     self.coords_major, self.lines_major):
            root.addChild(node)

        # Axes X (rouge) et Y (vert)
        self.coords_ax_x = coin.SoCoordinate3()
        self.coords_ax_y = coin.SoCoordinate3()
        for coords, color in ((self.coords_ax_x, COLOR_X),
                              (self.coords_ax_y, COLOR_Y)):
            sep = coin.SoSeparator()
            style = coin.SoDrawStyle()
            style.lineWidth = 2
            base = coin.SoBaseColor()
            base.rgb.setValue(*color)
            lines = coin.SoLineSet()
            lines.numVertices.setValue(2)
            for node in (style, base, coords, lines):
                sep.addChild(node)
            root.addChild(sep)

        self.switch.addChild(root)

    # ----------------------------------------------------- overlay d'échelle

    def _build_label(self, widget):
        label = QtWidgets.QLabel(widget)
        label.setObjectName("AdaptiveGridScaleLabel")
        label.setStyleSheet(LABEL_STYLE)
        label.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        label.hide()
        self.label = label
        self._resize_filter = _ResizeFilter(self, widget)
        widget.installEventFilter(self._resize_filter)

    def _place_label(self):
        if self.label is None or self._view_widget is None:
            return
        try:
            self.label.adjustSize()
            parent = self._view_widget
            self.label.move(
                parent.width() - self.label.width() - LABEL_MARGIN,
                parent.height() - self.label.height() - LABEL_MARGIN)
        except Exception:
            pass

    def _update_label(self, visible):
        if self.label is None:
            return
        try:
            if visible:
                self.label.setText(_format_spacing(self.spacing))
                self._place_label()
                self.label.show()
            else:
                self.label.hide()
        except Exception:
            pass

    # ------------------------------------------------------------- callbacks

    def _on_camera(self, *args):
        # Callback Coin : ne rien faire de lourd ici, juste (re)lancer le timer.
        try:
            if not self.detached:
                self.timer.start()
        except Exception:
            pass

    @_safe
    def _on_timer(self):
        self.update()

    def request_update(self):
        if not self.detached:
            self.timer.start()

    # ------------------------------------------------------------------ état

    def is_visible(self):
        try:
            return self.switch.whichChild.getValue() != -1
        except Exception:
            return False

    @staticmethod
    def _same_node(a, b):
        if a is None or b is None:
            return a is b
        try:
            return a.this == b.this
        except Exception:
            return a is b

    # ---------------------------------------------------------------- update

    @_safe
    def update(self):
        if self.detached:
            return
        try:
            cam = self.view.getCameraNode()
        except Exception:
            return    # vue morte : le détachement viendra du manager
        if cam is None:
            return

        # Caméra remplacée (ex. bascule ortho/perspective) : ré-attacher.
        if not self._same_node(cam, self.camera):
            try:
                self.sensor.detach()
            except Exception:
                pass
            self.camera = cam
            self.sensor.attach(cam)

        if not self.manager.should_show():
            self.switch.whichChild = -1
            self._update_label(False)
            return

        spacing = self._compute_spacing(cam)

        footprint = self.manager.footprint_half_extent(self.doc_name)
        half = max(MIN_HALF_EXTENT, MARGIN * footprint)

        # Arrondi au multiple supérieur de l'espacement majeur, plafond de
        # lignes : si trop de lignes, on grimpe l'échelle d'un palier.
        idx = LADDER.index(spacing)
        while True:
            major = spacing * 10.0
            half_r = math.ceil(half / major) * major
            if half_r / spacing <= MAX_LINES or idx + 1 >= len(LADDER):
                break
            idx += 1
            spacing = LADDER[idx]

        key = (spacing, half_r)
        if key != self._built_key:
            self._rebuild(spacing, half_r)
            self._built_key = key

        self.spacing = spacing
        self.half_extent = half_r
        self.switch.whichChild = coin.SO_SWITCH_ALL
        self._update_label(True)

    def _compute_spacing(self, cam):
        """Palier 1-2-5-10 tel qu'un carreau fasse >= 15 px à l'écran."""
        try:
            type_name = str(cam.getTypeId().getName())
            if "Perspective" in type_name:
                height = (2.0 * cam.focalDistance.getValue()
                          * math.tan(cam.heightAngle.getValue() / 2.0))
            else:
                height = cam.getViewVolume().getHeight()
            pixels = self.view.getSize()[1]
            if height <= 0 or pixels <= 0:
                return 10.0
            ppmm = pixels / height
        except Exception:
            return 10.0
        for s in LADDER:
            if s * ppmm >= PIXEL_THRESHOLD:
                return s
        return LADDER[-1]

    def _rebuild(self, spacing, half):
        n = int(round(half / spacing))
        minor_pts, minor_num = [], []
        major_pts, major_num = [], []
        for i in range(-n, n + 1):
            if i == 0:
                continue          # l'origine est dessinée par les axes
            c = i * spacing
            pts, num = (major_pts, major_num) if i % 10 == 0 \
                else (minor_pts, minor_num)
            pts.extend([(-half, c, 0.0), (half, c, 0.0),
                        (c, -half, 0.0), (c, half, 0.0)])
            num.extend([2, 2])

        self.coords_minor.point.setValues(0, len(minor_pts), minor_pts)
        self.coords_minor.point.setNum(len(minor_pts))
        self.lines_minor.numVertices.setValues(0, len(minor_num), minor_num)
        self.lines_minor.numVertices.setNum(len(minor_num))

        self.coords_major.point.setValues(0, len(major_pts), major_pts)
        self.coords_major.point.setNum(len(major_pts))
        self.lines_major.numVertices.setValues(0, len(major_num), major_num)
        self.lines_major.numVertices.setNum(len(major_num))

        self.coords_ax_x.point.setValues(
            0, 2, [(-half, 0.0, 0.0), (half, 0.0, 0.0)])
        self.coords_ax_y.point.setValues(
            0, 2, [(0.0, -half, 0.0), (0.0, half, 0.0)])

    # ------------------------------------------------------------------- fin

    def detach(self):
        if self.detached:
            return
        self.detached = True
        try:
            self.timer.stop()
        except Exception:
            pass
        try:
            self.sensor.detach()
        except Exception:
            pass
        try:
            if self._sg.findChild(self.switch) >= 0:
                self._sg.removeChild(self.switch)
        except Exception:
            pass
        try:
            if self._view_widget is not None and self._resize_filter is not None:
                self._view_widget.removeEventFilter(self._resize_filter)
            if self.label is not None:
                self.label.deleteLater()
        except Exception:
            pass
        self.label = None
        self._view_widget = None
