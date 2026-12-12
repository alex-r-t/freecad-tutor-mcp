"""Strict Pydantic input schemas for structured MCP tool arguments.

Replacing raw ``dict[str, Any]`` inputs with typed models makes MCP JSON Schemas
self-documenting for LLM clients and rejects unknown or mistyped keys before
calling FreeCAD.
"""

from typing import Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SketchLineGeometry(_StrictModel):
    type: Literal["line"]
    start: list[float] = Field(min_length=2, max_length=3, description="Start [x, y] in mm")
    end: list[float] = Field(min_length=2, max_length=3, description="End [x, y] in mm")
    construction: bool = Field(default=False, description="True for blue construction geometry")


class SketchPolylineGeometry(_StrictModel):
    type: Literal["polyline"]
    points: list[list[float]] = Field(min_length=2, description="Ordered list of [x, y] vertices in mm")
    closed: bool = Field(default=False, description="Close last vertex back to first vertex")
    construction: bool = False


class SketchRectangleGeometry(_StrictModel):
    type: Literal["rectangle"]
    x: float = Field(default=0.0, description="Bottom-left X in mm")
    y: float = Field(default=0.0, description="Bottom-left Y in mm")
    width: float = Field(gt=0.0, description="Rectangle width in mm")
    height: float = Field(gt=0.0, description="Rectangle height in mm")
    construction: bool = False


class SketchCircleGeometry(_StrictModel):
    type: Literal["circle"]
    center: list[float] = Field(min_length=2, max_length=3, description="Center [x, y] in mm")
    radius: float = Field(gt=0.0, description="Circle radius in mm")
    construction: bool = False


class SketchArcGeometry(_StrictModel):
    type: Literal["arc"]
    center: list[float] = Field(min_length=2, max_length=3, description="Center [x, y] in mm")
    radius: float = Field(gt=0.0, description="Arc radius in mm")
    start_angle_deg: float = Field(description="Start angle in degrees")
    end_angle_deg: float = Field(description="End angle in degrees")
    construction: bool = False


class SketchSlotGeometry(_StrictModel):
    type: Literal["slot"]
    start: list[float] = Field(min_length=2, max_length=3, description="First arc center [x, y] in mm")
    end: list[float] = Field(min_length=2, max_length=3, description="Second arc center [x, y] in mm")
    radius: float | None = Field(default=None, gt=0.0, description="Slot half-width radius in mm")
    width: float | None = Field(default=None, gt=0.0, description="Total slot width in mm (used if radius omitted)")
    construction: bool = False

    @model_validator(mode="after")
    def _require_radius_or_width(self) -> "SketchSlotGeometry":
        if self.radius is None and self.width is None:
            raise ValueError("Slot geometry requires either 'radius' or 'width'.")
        return self


class SketchPolygonGeometry(_StrictModel):
    type: Literal["polygon"]
    sides: int = Field(default=6, ge=3, description="Number of polygon sides (>= 3)")
    center: list[float] = Field(default_factory=lambda: [0.0, 0.0], min_length=2, max_length=3)
    radius: float = Field(gt=0.0, description="Circumscribed radius in mm (or apothem if inscribed=True)")
    inscribed: bool = False
    angle_deg: float = 0.0
    construction: bool = False


SketchGeometrySpec = Union[
    SketchLineGeometry,
    SketchPolylineGeometry,
    SketchRectangleGeometry,
    SketchCircleGeometry,
    SketchArcGeometry,
    SketchSlotGeometry,
    SketchPolygonGeometry,
]


class SketchConstraintSpec(_StrictModel):
    """Canonical FreeCAD Sketcher constraint specification."""

    type: str = Field(
        description=(
            "Sketcher constraint type: 'Coincident', 'Horizontal', 'Vertical', 'Block', 'Lock', "
            "'Distance', 'DistanceX', 'DistanceY', 'Radius', 'Diameter', 'Angle', "
            "'Parallel', 'Perpendicular', 'Tangent', 'Equal', 'PointOnObject', 'Symmetric'."
        )
    )
    first: int = Field(
        description="Zero-based primary geometry index (-1/-2 for H/V sketch axes, -3... for external geometry)."
    )
    first_pos: int | None = Field(
        default=None,
        description="Optional sub-point on `first`: 1=StartPoint, 2=EndPoint, 3=Center (required for Coincident, Lock, PointOnObject).",
    )
    second: int | None = Field(default=None, description="Optional secondary geometry index.")
    second_pos: int | None = Field(default=None, description="Optional sub-point on `second` (1, 2, or 3).")
    third: int | None = Field(default=None, description="Optional third geometry index (e.g. Symmetric axis).")
    third_pos: int | None = Field(default=None, description="Optional sub-point on `third` (e.g. Symmetric center point).")
    value: float | None = Field(default=None, description="Numeric dimension in mm (or degrees for Angle).")
    is_radians: bool = Field(default=False, description="Set True only if Angle `value` is already in radians.")
    name: str | None = Field(default=None, description="Optional constraint name (for referencing in expressions).")


class SketchConstraintUpdateSpec(_StrictModel):
    index: int | None = Field(default=None, ge=0, description="Zero-based constraint index to modify.")
    name: str | None = Field(default=None, description="Existing constraint name to modify (if `index` omitted).")
    value: float | None = Field(default=None, description="New datum value in mm (or degrees for Angle).")
    is_radians: bool = False
    new_name: str | None = None
    driving: bool | None = Field(default=None, description="True for driving dimension, False for reference (blue).")
    active: bool | None = Field(default=None, description="Enable/disable constraint without deleting it.")

    @model_validator(mode="after")
    def _require_index_or_name(self) -> "SketchConstraintUpdateSpec":
        if self.index is None and not (self.name and self.name.strip()):
            raise ValueError("Constraint update requires either 'index' or non-empty 'name'.")
        return self


class SketchExternalGeometrySpec(_StrictModel):
    object: str = Field(description="Source feature or datum object name (e.g. 'Pad', 'DatumPlane').")
    subelement: str = Field(description="Sub-element edge or vertex name (e.g. 'Edge3', 'Vertex1').")
    defining: bool | None = None
    intersection: bool | None = None


class SketchCornerFilletSpec(_StrictModel):
    geo1: int = Field(ge=0, description="First line geometry index.")
    geo2: int = Field(ge=0, description="Second intersecting line geometry index.")
    point1: list[float] = Field(min_length=2, max_length=3, description="Point [x, y] on geo1 near the corner.")
    point2: list[float] = Field(min_length=2, max_length=3, description="Point [x, y] on geo2 near the corner.")
    radius: float = Field(gt=0.0, description="Corner fillet radius in mm.")


class VarSetVariableSpec(_StrictModel):
    name: str = Field(min_length=1, description="Variable property identifier (e.g. 'WallThickness').")
    type: str = Field(
        default="Length",
        description="Type: 'Length', 'Distance', 'Float', 'Int', 'Angle', 'String', 'Bool', or 'App::Property*'.",
    )
    value: float | int | bool | str | None = Field(default=None, description="Initial variable value.")
    group: str = Field(default="Dimensions", description="Property group shown in the Data tab.")


class PartPrimitiveDimensions(_StrictModel):
    length: float | None = Field(default=None, gt=0.0, description="Box length (X) in mm.")
    width: float | None = Field(default=None, gt=0.0, description="Box width (Y) in mm.")
    height: float | None = Field(default=None, gt=0.0, description="Box/Cylinder/Cone height (Z) in mm.")
    radius: float | None = Field(default=None, gt=0.0, description="Cylinder or Sphere radius in mm.")
    radius1: float | None = Field(default=None, gt=0.0, description="Cone bottom radius in mm.")
    radius2: float | None = Field(default=None, ge=0.0, description="Cone top radius in mm.")
    angle: float | None = Field(default=None, gt=0.0, le=360.0, description="Optional Cylinder sweep angle in degrees.")
