"""Version-aware Qt QMetaType ID tables (Qt 4/5 vs Qt 6)."""

from __future__ import annotations

# Qt 5 QMetaType::Type numeric IDs (used by InoTouchPad V1R7C03SPC2)
QT5_METATYPES: dict[int, str] = {
    0: "Invalid",
    1: "bool",
    2: "int",
    3: "uint",
    4: "qlonglong",
    5: "qulonglong",
    6: "double",
    7: "QChar",
    8: "QVariantMap",
    9: "QVariantList",
    10: "QString",
    11: "QStringList",
    12: "QByteArray",
    13: "QBitArray",
    19: "QRect",
    20: "QRectF",
    21: "QSize",
    22: "QSizeF",
    23: "QLine",
    24: "QLineF",
    25: "QPoint",
    26: "QPointF",
    28: "QVariantHash",
    64: "QFont",
    65: "QPixmap",
    66: "QBrush",
    67: "QColor",
    68: "QPalette",
    69: "QIcon",
    70: "QImage",
    71: "QPolygon",
    72: "QRegion",
    75: "QSizePolicy",
    76: "QKeySequence",
    77: "QPen",
    81: "QTransform",
    87: "QPolygonF",
}

# Qt 4.8 QVariant/QMetaType ids for the subset decoded here. Qt 4.8 shares the
# classic 0..87 ids with Qt 5 (verified against V1R7C03SPC2 clipboard payloads:
# 64 = QFont, 67 = QColor, 77 = QPen, and QPen uses the Qt_4_3+ stream layout),
# so the mapping is identical; it exists separately so version routing is explicit.
QT4_METATYPES: dict[int, str] = dict(QT5_METATYPES)

# Qt 6 QMetaType::Type numeric IDs (prepared for future ITP major upgrades)
QT6_METATYPES: dict[int, str] = {
    0: "Invalid",
    1: "bool",
    2: "int",
    3: "uint",
    4: "qlonglong",
    5: "qulonglong",
    6: "double",
    7: "QChar",
    8: "QVariantMap",
    9: "QVariantList",
    10: "QString",
    11: "QStringList",
    12: "QByteArray",
    13: "QBitArray",
    19: "QRect",
    20: "QRectF",
    21: "QSize",
    22: "QSizeF",
    23: "QLine",
    24: "QLineF",
    25: "QPoint",
    26: "QPointF",
    4096: "QFont",
    4097: "QPixmap",
    4098: "QBrush",
    4099: "QColor",
    4100: "QPalette",
    4101: "QIcon",
    4102: "QImage",
    4103: "QPolygon",
    4104: "QRegion",
    4107: "QSizePolicy",
    4108: "QKeySequence",
    4109: "QPen",
    4113: "QTransform",
    4119: "QPolygonF",
}


def get_metatype_table(qt_major: int = 5) -> dict[int, str]:
    if qt_major == 4:
        return QT4_METATYPES
    if qt_major == 5:
        return QT5_METATYPES
    if qt_major == 6:
        return QT6_METATYPES
    raise ValueError(f"Unsupported Qt major version: {qt_major}")


def get_metatype_name(qtype: int, qt_major: int = 5) -> str:
    table = get_metatype_table(qt_major)
    return table.get(qtype, f"Unknown({qtype})")
