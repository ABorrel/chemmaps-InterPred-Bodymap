"""
The ordered steps of a rebuild.

Every step takes a BuildContext and returns a message. A step only selects rows
that are still missing its output, so rerunning a run resumes it rather than
repeating work. The runner records one BuildStep row per entry here.
"""

from .chemicals import carry_over, load_chemicals
from .compute import descriptors, interferences, opera
from .coords import coords
from .schema import create_schema, views

STEPS = (
    ("create_schema", create_schema),
    ("load_chemicals", load_chemicals),
    ("carry_over", carry_over),
    ("descriptors", descriptors),
    ("opera", opera),
    ("interferences", interferences),
    ("coords", coords),
    ("views", views),
)

STEP_NAMES = tuple(name for name, _ in STEPS)
