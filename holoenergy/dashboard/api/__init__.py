"""JSON API behind the HoloEnergy web application.

Every value the browser shows is computed by the Python package a script would use; the browser
sends documents or project operations and renders the answers. Modules:

* :mod:`.projects`, :mod:`.project_ops` - project store, operations, stage status (view model)
* :mod:`.robots`, :mod:`.actuators` - predefined/custom robots, actuator editing, battery
* :mod:`.equipment`, :mod:`.equipment_view` - catalogue, instances, rails, custom hardware
* :mod:`.missions`, :mod:`.scenarios` - objective phases, environment, HoloOcean scenario
* :mod:`.simulation` - readiness, HoloOcean session seam, offline analysis
* :mod:`.runs`, :mod:`.results` - saved runs, offline jobs, results view, comparison
* :mod:`.legacy`, :mod:`.yaml_io`, :mod:`.errors` - document endpoints, YAML, errors
"""

import time  # noqa: F401 - tests patch api.time.strftime (run ids)

from .errors import ApiError, error, plain, sanitize
from .legacy import (
    DEFAULT_MISSION,
    TEMPLATES,
    catalog,
    catalog_item,
    compare,
    custom_component,
    preflight_check,
    robot_summary,
    templates,
)
from .runs import (
    display_values,
    job_status,
    list_runs,
    load_run,
    result,
    run_energy_only,
    start_run,
)
from .runs import prepare_run as _prepare_run
from .yaml_io import import_document, to_yaml

__all__ = [
    "ApiError",
    "DEFAULT_MISSION",
    "TEMPLATES",
    "_prepare_run",
    "catalog",
    "catalog_item",
    "compare",
    "custom_component",
    "display_values",
    "error",
    "import_document",
    "job_status",
    "list_runs",
    "load_run",
    "plain",
    "preflight_check",
    "result",
    "robot_summary",
    "run_energy_only",
    "sanitize",
    "start_run",
    "templates",
    "to_yaml",
]
