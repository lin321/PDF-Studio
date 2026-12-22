"""Shared, platform-neutral arrows for application dialog controls."""
from pathlib import Path


_ASSETS = Path(__file__).with_name("assets")
_DOWN = (_ASSETS / "chevron-down.svg").as_posix()
_UP = (_ASSETS / "chevron-up.svg").as_posix()

DIALOG_CONTROL_STYLE = """
    QComboBox { padding-right:30px; }
    QComboBox::drop-down {
        subcontrol-origin:padding; subcontrol-position:top right; width:28px;
        border:none; border-top-right-radius:6px; border-bottom-right-radius:6px;
        background:transparent;
    }
    QComboBox::drop-down:hover { background:#f3f5f8; }
    QComboBox::down-arrow { image:url(@DOWN@); width:10px; height:10px; }
    QSpinBox, QDoubleSpinBox { padding-right:22px; }
    QSpinBox::up-button, QDoubleSpinBox::up-button,
    QSpinBox::down-button, QDoubleSpinBox::down-button {
        subcontrol-origin:border; subcontrol-position:right; width:19px;
        border:none; margin:2px; border-radius:4px; background:transparent;
    }
    QSpinBox::up-button, QDoubleSpinBox::up-button { subcontrol-position:right top; }
    QSpinBox::down-button, QDoubleSpinBox::down-button { subcontrol-position:right bottom; }
    QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
    QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
        background:#f3f5f8;
    }
    QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
        image:url(@UP@); width:8px; height:8px;
    }
    QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
        image:url(@DOWN@); width:8px; height:8px;
    }
""".replace("@DOWN@", _DOWN).replace("@UP@", _UP)
