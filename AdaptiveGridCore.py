"""AdaptiveGrid — gestionnaire central.

GridManager (singleton) : registre des instances de grille (une par vue 3D),
observateur de documents, filtre workbench / édition d'esquisse, calcul de
l'empreinte XY des objets visibles, et API module pour un futur snap.
"""

import traceback

import FreeCAD as App
import FreeCADGui as Gui

_manager = None

MAX_ERRORS = 5
ALLOWED_WORKBENCHES = ("PartWorkbench", "PartDesignWorkbench")
SKIP_TYPE_PREFIXES = (
    "App::Origin", "App::Line", "App::Plane", "App::Placement",
    "Part::Datum",
    "PartDesign::Coordinate", "PartDesign::Line",
    "PartDesign::Plane", "PartDesign::Point",
    "Sketcher::SketchObject",
)


def get_manager():
    """Retourne le singleton GridManager (créé au premier appel)."""
    global _manager
    if _manager is None:
        _manager = GridManager()
    return _manager


def _log_error(context):
    App.Console.PrintWarning(
        "AdaptiveGrid: erreur (%s) :\n%s\n" % (context, traceback.format_exc()))


def _safe(fn):
    """Décorateur anti-crash : logue, compte les erreurs, coupe-circuit à 5."""
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:
            _log_error(fn.__name__)
            mgr = _manager
            if mgr is not None:
                mgr._errors += 1
                if mgr._errors >= MAX_ERRORS and not mgr._disabled:
                    App.Console.PrintWarning(
                        "AdaptiveGrid: trop d'erreurs, "
                        "désactivation pour cette session.\n")
                    try:
                        mgr.shutdown()
                    except Exception:
                        pass
        return None
    return wrapper


class _DocObserver(object):
    """Observateur App : cycle de vie des documents + invalidation bbox."""

    def __init__(self, mgr):
        self._mgr = mgr

    def slotCreatedDocument(self, doc):
        self._mgr._schedule_ensure()

    def slotActivateDocument(self, doc):
        self._mgr._schedule_ensure()

    def slotDeletedDocument(self, doc):
        try:
            self._mgr._drop_document(doc.Name)
        except Exception:
            _log_error("slotDeletedDocument")

    def slotChangedObject(self, obj, prop):
        try:
            self._mgr._invalidate(obj.Document.Name)
        except Exception:
            pass

    def slotRecomputedDocument(self, doc):
        try:
            self._mgr._invalidate(doc.Name)
        except Exception:
            pass


class GridManager(object):

    def __init__(self):
        from PySide import QtCore, QtWidgets

        self._errors = 0
        self._disabled = False
        self.instances = []        # GridInstance actives (une par vue 3D)
        self._bbox_cache = {}      # doc.Name -> demi-empreinte XY (mm)

        # Débounce des recomputes de bbox (les recalculs arrivent en rafale).
        self._bbox_timer = QtCore.QTimer()
        self._bbox_timer.setSingleShot(True)
        self._bbox_timer.setInterval(250)
        self._bbox_timer.timeout.connect(self._refresh_all)

        self._observer = _DocObserver(self)
        App.addDocumentObserver(self._observer)

        mw = Gui.getMainWindow()
        mdi = mw.findChild(QtWidgets.QMdiArea)
        if mdi is not None:
            mdi.subWindowActivated.connect(self._on_subwindow)

        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ------------------------------------------------------------------ hooks

    @_safe
    def on_workbench_activated(self):
        if self._disabled:
            return
        self._ensure_active_view()
        self._refresh_all()

    @_safe
    def _on_subwindow(self, sub):
        if self._disabled:
            return
        self._ensure_active_view()
        self._refresh_all()

    @_safe
    def _schedule_ensure(self):
        # La vue 3D d'un nouveau document apparaît un peu après le slot :
        # on repasse dans la boucle d'événements avant de la chercher.
        if self._disabled:
            return
        from PySide import QtCore
        QtCore.QTimer.singleShot(300, self.on_workbench_activated)

    # -------------------------------------------------------------- instances

    def _active_3d_view(self):
        ad = Gui.ActiveDocument
        if ad is None:
            return None
        view = ad.ActiveView
        if view is None or not hasattr(view, "getSceneGraph"):
            return None
        return view

    def _find_instance(self, view):
        try:
            sg = view.getSceneGraph()
        except Exception:
            return None
        for inst in self.instances:
            try:
                if sg.findChild(inst.switch) >= 0:
                    return inst
            except Exception:
                continue
        return None

    def _active_view_widget(self):
        """Widget Qt du subwindow MDI actif (pour l'overlay), ou None."""
        try:
            from PySide import QtWidgets
            mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
            sub = mdi.activeSubWindow() if mdi is not None else None
            return sub.widget() if sub is not None else None
        except Exception:
            return None

    @_safe
    def _ensure_active_view(self):
        view = self._active_3d_view()
        if view is None:
            return
        if self._find_instance(view) is not None:
            return
        if App.ActiveDocument is None:
            return
        from AdaptiveGridScene import GridInstance
        inst = GridInstance(self, view, App.ActiveDocument.Name,
                            self._active_view_widget())
        self.instances.append(inst)
        inst.request_update()

    @_safe
    def _refresh_all(self):
        for inst in list(self.instances):
            inst.request_update()

    @_safe
    def _drop_document(self, doc_name):
        self._bbox_cache.pop(doc_name, None)
        for inst in [i for i in self.instances if i.doc_name == doc_name]:
            inst.detach()
            self.instances.remove(inst)

    def _invalidate(self, doc_name):
        if self._disabled:
            return
        self._bbox_cache.pop(doc_name, None)
        try:
            self._bbox_timer.start()
        except Exception:
            pass

    # ----------------------------------------------------------------- règles

    def should_show(self):
        """La grille est visible ssi workbench Part/PartDesign, hors édition."""
        try:
            wb = Gui.activeWorkbench().name()
        except Exception:
            return False
        if wb not in ALLOWED_WORKBENCHES:
            return False
        try:
            ad = Gui.ActiveDocument
            if ad is not None and ad.getInEdit() is not None:
                return False
        except Exception:
            pass
        return True

    def footprint_half_extent(self, doc_name):
        """Demi-empreinte XY (mm) des objets visibles, centrée origine. Cachée."""
        if doc_name in self._bbox_cache:
            return self._bbox_cache[doc_name]
        half = 0.0
        try:
            doc = App.getDocument(doc_name)
        except Exception:
            return 0.0
        for obj in doc.Objects:
            try:
                if obj.TypeId.startswith(SKIP_TYPE_PREFIXES):
                    continue
                vo = getattr(obj, "ViewObject", None)
                if vo is None or not vo.Visibility:
                    continue
                shape = getattr(obj, "Shape", None)
                if shape is None:
                    continue
                bb = shape.BoundBox
                if not bb.isValid():
                    continue
                half = max(half, abs(bb.XMin), abs(bb.XMax),
                           abs(bb.YMin), abs(bb.YMax))
            except Exception:
                continue
        self._bbox_cache[doc_name] = half
        return half

    # -------------------------------------------------- API publique (snap…)

    def current_spacing(self, view=None):
        """Espacement mineur actif (mm) de la grille de `view` (ou 1re visible)."""
        inst = self._find_instance(view) if view is not None else None
        if inst is None:
            for i in self.instances:
                if i.spacing is not None:
                    inst = i
                    break
        return inst.spacing if inst is not None else None

    def snap_point(self, vec, view=None):
        """Arrondit X/Y de `vec` au nœud de grille le plus proche (Z intact)."""
        s = self.current_spacing(view)
        if not s:
            return vec
        return App.Vector(round(vec.x / s) * s, round(vec.y / s) * s, vec.z)

    def grid_info(self, view=None):
        inst = self._find_instance(view) if view is not None else None
        if inst is None and self.instances:
            inst = self.instances[0]
        if inst is None:
            return None
        return {
            "spacing": inst.spacing,
            "major_spacing": inst.spacing * 10 if inst.spacing else None,
            "half_extent": inst.half_extent,
            "visible": inst.is_visible(),
        }

    # ------------------------------------------------------------------- fin

    def shutdown(self):
        self._disabled = True
        try:
            self._bbox_timer.stop()
        except Exception:
            pass
        for inst in list(self.instances):
            try:
                inst.detach()
            except Exception:
                pass
        self.instances = []
        try:
            App.removeDocumentObserver(self._observer)
        except Exception:
            pass
