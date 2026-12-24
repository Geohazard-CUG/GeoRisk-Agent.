import os
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from qgis.core import QgsApplication  # noqa: E402
from qgis.PyQt.QtCore import QTimer  # noqa: E402

from qgis_plugin.landslide_ai_qgis.dock_widget import (  # noqa: E402
    LandslideAIDock,
)


class FakeIface:
    @staticmethod
    def mainWindow():
        return None


def main() -> None:
    app = QgsApplication([], False)
    app.initQgis()
    dock = LandslideAIDock(
        FakeIface(),
        None,
        PROJECT_ROOT / "qgis_plugin" / "landslide_ai_qgis",
    )
    dock.resize(620, 760)
    dock.show()
    app.processEvents()

    output = PROJECT_ROOT / "output" / "ui" / "dock_preview.png"
    output.parent.mkdir(parents=True, exist_ok=True)
    dock.grab().save(str(output))
    print(output)
    sys.stdout.flush()
    dock.close()
    os._exit(0)


if __name__ == "__main__":
    main()
