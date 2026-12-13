"""Keep a trained model as a JSON file, and take nothing in it on trust when reading it back."""

import json
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any

from .config import Config
from .errors import ConfigError
from .files import read_json, write_atomically
from .scalars import number
from .thermal import HorizonError, ThermalModel
from .training import TrainedModel, model_inputs

_FORMAT = 1
# A model file is a few thousand characters. A much longer one is not this tool's.
_MAX_CHARACTERS = 100_000


def save_model(trained: TrainedModel, path: Path) -> None:
    """Write the model file, replacing any old one in a single step."""
    write_atomically(path, json.dumps({"format": _FORMAT, **asdict(trained)}, indent=2) + "\n")


def load_model(path: Path, config: Config) -> TrainedModel:
    """Read a model file, and check that train could have written it for this configuration.

    ``decide`` moves a thermostat on what the file holds.
    """
    try:
        stored = read_json(path, _MAX_CHARACTERS)
    except FileNotFoundError as error:
        raise ConfigError(f"no model at {path}; run `hvac-predict train` first") from error
    except (OSError, ValueError) as error:
        raise ConfigError(f"cannot read the model at {path}: {error}") from error
    not_a_model = ConfigError(
        f"{path} is not a model this version understands; run `hvac-predict train` again"
    )
    try:
        trained = _trained(stored)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise not_a_model from error
    if trained.inputs != model_inputs(config):
        raise ConfigError(
            "the units, history queries, location or training settings changed since "
            f"{path} was trained; run `hvac-predict train` again"
        )
    if shortcoming := trained.shortcoming(config):
        raise not_a_model from ValueError(shortcoming)
    return trained


def _trained(stored: Any) -> TrainedModel:
    """Build a model from what a model file held, or raise if it has not the form of one."""
    if _count(stored.pop("format")) != _FORMAT:
        raise ValueError(f"expected format {_FORMAT}")
    table = _table(stored, TrainedModel)
    fitted = _table(table["model"], ThermalModel)
    light_scale = table["light_scale"]
    return TrainedModel(
        model=ThermalModel(
            {name: number(weight) for name, weight in fitted["coefficients"].items()},
            _count(fitted["step_seconds"]),
            number(fitted["lag_hours"]),
        ),
        light_scale=None if light_scale is None else number(light_scale),
        inputs=table["inputs"],
        trained_at=_text(table["trained_at"]),
        history_days=number(table["history_days"]),
        windows=_count(table["windows"]),
        rate_error=number(table["rate_error"]),
        holdout=[
            HorizonError(
                hours=number(entry["hours"]),
                model_error=number(entry["model_error"]),
                no_change_error=number(entry["no_change_error"]),
                runs=_count(entry["runs"]),
            )
            for entry in (_table(each, HorizonError) for each in table["holdout"])
        ],
    )


def _table(value: object, cls: type) -> dict[str, Any]:
    """Return a table of a model file, which holds the fields of ``cls`` and no others."""
    if not isinstance(value, dict) or value.keys() != {spec.name for spec in fields(cls)}:
        raise ValueError(value)
    return value


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(value)
    return value


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(value)
    return value
