"""Immutable, acquisition-order input from one UTF-8 CSV snapshot."""

from __future__ import annotations

import csv
import hashlib
import io
import os
from dataclasses import dataclass
from math import isfinite
from typing import Mapping

FIELDS = ("x", "y", "z", "thickness")
COORD_FACTORS = {"mm": 1., "cm": 10., "m": 1000., "in": 25.4, "inch": 25.4,
                 "µm": .001, "μm": .001, "um": .001}
THICK_FACTORS = {"µm": 1., "μm": 1., "um": 1., "mm": 1000., "nm": .001}


@dataclass(frozen=True)
class ThicknessRow:
    line: int
    ordinal: int
    xyz: tuple[float, float, float] | None
    thickness: float | None
    xyz_mm: tuple[float, float, float] | None
    thickness_um: float | None
    issues: tuple[str, ...]
    raw_values: tuple[str, ...]


@dataclass(frozen=True)
class ThicknessBatch:
    rows: tuple[ThicknessRow, ...]
    digest: str
    columns: tuple[str, ...]
    mapping: tuple[tuple[str, str], ...]
    coordinate_unit: str
    thickness_unit: str
    retained_bytes: int
    source: str


class ThicknessInputError(ValueError):
    pass


def _numeric(text):
    try:
        number = float(text)
    except ValueError:
        return None
    return number if isfinite(number) else None


def _row(line, ordinal, record, indexes, column_count, coordinate_scale, reading_scale):
    raw = tuple(record[i] if i < len(record) else "" for i in indexes)
    coordinates = tuple(map(_numeric, raw[:3]))
    issues = [f"invalid {axis} coordinate" for axis, value in zip("xyz", coordinates) if value is None]
    xyz = coordinates if not issues else None
    if len(record) != column_count:
        issues.append("row has wrong number of columns")
    thickness = _numeric(raw[3])
    if thickness is None:
        issues.append("invalid thickness")
    elif thickness < 0:
        issues.append("negative thickness")
        thickness = None

    xyz_mm = tuple(value * coordinate_scale for value in xyz) if xyz is not None else None
    if xyz_mm is not None and not all(map(isfinite, xyz_mm)):
        xyz_mm = None
        issues.append("normalized coordinate overflow")
    thickness_um = thickness * reading_scale if thickness is not None else None
    if thickness_um is not None and not isfinite(thickness_um):
        thickness_um = None
        issues.append("normalized thickness overflow")
    return ThicknessRow(line, ordinal, xyz, thickness, xyz_mm, thickness_um, tuple(issues), raw)


def read_thickness_csv(path, *, mapping: Mapping[str, str] | None = None, coordinate_unit="mm",
                       thickness_unit="µm", max_bytes=64 * 1024 * 1024, cancel=None) -> ThicknessBatch:
    if coordinate_unit not in COORD_FACTORS:
        raise ThicknessInputError(f"不支持的坐标单位 {coordinate_unit}")
    if thickness_unit not in THICK_FACTORS:
        raise ThicknessInputError(f"不支持的膜厚单位 {thickness_unit}")
    if cancel is not None and cancel():
        raise InterruptedError("厚度预览已取消")
    with open(path, "rb") as source:
        data = source.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ThicknessInputError("CSV 超过本次预览的字节上限，请刷新预览。")
    digest = hashlib.sha256(data).hexdigest()
    try:
        reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        header = next(reader)
        if len(set(header)) != len(header):
            raise ThicknessInputError("CSV 表头包含重复的列名。")
        selected = dict(mapping) if mapping is not None else dict(zip(FIELDS, FIELDS))
        if set(selected) != set(FIELDS) or any(not isinstance(value, str) for value in selected.values()):
            raise ThicknessInputError("请为 X、Y、Z 和膜厚各指定一列。")
        if len(set(selected.values())) != 4:
            raise ThicknessInputError("坐标和膜厚需要四个不同的 CSV 列。")
        if any(value not in header for value in selected.values()):
            columns = "、".join(header)
            raise ThicknessInputError(f"CSV 缺少映射列。文件的列名为 {columns}")
        indexes = tuple(header.index(selected[field]) for field in FIELDS)
        rows = []
        last_line = reader.line_num
        coordinate_scale = COORD_FACTORS[coordinate_unit]
        reading_scale = THICK_FACTORS[thickness_unit]
        retained = len(data)
        for ordinal, record in enumerate(reader, 1):
            if ordinal % 512 == 1 and cancel is not None and cancel():
                raise InterruptedError("厚度预览已取消")
            item = _row(last_line + 1, ordinal, record, indexes, len(header), coordinate_scale, reading_scale)
            rows.append(item)
            retained += 128 + sum(len(text.encode("utf-8")) for text in item.raw_values)
            last_line = reader.line_num
    except (UnicodeError, StopIteration, csv.Error) as error:
        raise ThicknessInputError(f"无法读取带表头的 UTF-8 CSV · {error}") from error
    return ThicknessBatch(tuple(rows), digest, tuple(header), tuple((key, selected[key]) for key in FIELDS),
                          coordinate_unit, thickness_unit, retained, os.fspath(path))

