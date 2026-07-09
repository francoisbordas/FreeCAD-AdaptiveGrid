# AdaptiveGrid — bootstrap.
# Grille XY adaptative (zoom + taille des pièces) pour Part / PartDesign.
# Ce fichier doit être INCAPABLE de casser le démarrage de FreeCAD :
# tout est sous try/except, le coeur est importé paresseusement au premier
# changement de workbench (GUI garantie prête à ce moment-là).


# NOTE : ne PAS ajouter de package.xml minimal ici — FreeCAD 1.x ignore alors
# complètement le module (InitGui.py plus exécuté). Init.py est requis.


def _adaptive_grid_boot():
    try:
        import AdaptiveGridCore
        AdaptiveGridCore.get_manager().on_workbench_activated()
    except Exception:
        try:
            import FreeCAD
            import traceback
            FreeCAD.Console.PrintWarning(
                "AdaptiveGrid: erreur au démarrage :\n"
                + traceback.format_exc() + "\n")
        except Exception:
            pass


try:
    import FreeCADGui
    FreeCADGui.getMainWindow().workbenchActivated.connect(_adaptive_grid_boot)
except Exception:
    try:
        import FreeCAD
        import traceback
        FreeCAD.Console.PrintWarning(
            "AdaptiveGrid: échec du chargement :\n"
            + traceback.format_exc() + "\n")
    except Exception:
        pass
