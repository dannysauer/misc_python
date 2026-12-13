"""Fit the thermal model to VictoriaMetrics history, and judge whether the result is fit to use."""

import math
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

import numpy as np

from .config import Config, TrainingSettings
from .errors import DataError
from .grid import TimeGrid
from .history import History, load_history
from .solar import clear_sky_irradiance, light_per_irradiance
from .thermal import Fit, HorizonError, ThermalModel, backtest, fit
from .victoriametrics import VictoriaMetrics

# The history is split by age. The oldest part fits a model for each candidate
# lag time, the next part picks the lag time, and the newest part is kept back
# to report how well that choice predicts history it had no hand in.
TUNING_SHARE, HOLDOUT_SHARE = 0.2, 0.2
_LAG_CANDIDATES_HOURS = (1.0, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0, 24.0, 32.0, 48.0)
_HORIZONS_HOURS = (1.0, 2.0, 4.0, 8.0)


@dataclass(frozen=True)
class TrainedModel:
    """A fitted model together with what is needed to use and judge it.

    ``model``, ``windows`` and ``rate_error`` describe the fit to all of the
    history. ``holdout`` is how a model fitted the same way to the older part
    of the history predicted the newest part, which the saved model has seen.
    """

    model: ThermalModel
    # What the light sensor reads per W/m² of clear-sky irradiance, to turn a
    # cloud forecast into its units. None when no light sensor is configured.
    light_scale: float | None
    inputs: dict[str, Any]
    trained_at: str
    history_days: float
    windows: int
    rate_error: float
    holdout: list[HorizonError]

    def shortcoming(self, config: Config) -> str | None:
        """Return why this model should not control a thermostat under ``config``, if it should not.

        train writes no model that has a shortcoming, so a model file that
        holds one was changed after it was written.
        """
        light = self.light_scale
        # The step decides which grid the history is read on, and the lag time how much of it.
        if self.model.step_seconds != config.training.step_seconds:
            return "the model was fitted on another step than the configured one"
        if self.model.lag_hours not in _LAG_CANDIDATES_HOURS:
            return "the model has a lag time that train does not try"
        # train calibrates a light sensor exactly when one is configured.
        if not (light is not None and light > 0 if config.history.solar else light is None):
            return "the model's light scale does not go with history.solar"
        errors = [self.rate_error]
        errors += [e for each in self.holdout for e in (each.model_error, each.no_change_error)]
        if not all(map(math.isfinite, errors)):
            return "the fit or its check came out with an error that is not a finite number"
        if not self.model.follows_outdoors:
            return "the fit found no link between outdoor and indoor temperature"
        if not self.holdout:
            return "no gap-free stretch of history was long enough to check the model against"
        if _mean_error(self.holdout) >= np.mean([each.no_change_error for each in self.holdout]):
            return "the model predicts no better than assuming the temperature does not change"
        return None


def train(config: Config, metrics: VictoriaMetrics, *, now: float) -> TrainedModel:
    """Fit the model to the configured history and check it against the newest part.

    The lag time of the smoothed terms is not a weight the fit can solve for, so
    each candidate is tried and the one that predicts best is kept.
    """
    settings = config.training
    grid = TimeGrid.covering(now, settings.days * 86400, settings.step_seconds)
    history = load_history(metrics, config, grid)
    readings = np.flatnonzero(np.isfinite(history.indoor))
    if not readings.size:
        raise DataError("history.indoor_temp returned no readings for the training period")
    # The history may be shorter than the period asked for; split what there is.
    span = grid.size - readings[0]
    holdout_start = grid.size - int(span * HOLDOUT_SHARE)
    tuning_start = holdout_start - int(span * TUNING_SHARE)

    lag_hours = _best_lag(history, settings, tuning_start, holdout_start)
    older = _fit(history, settings, lag_hours, until=holdout_start)
    final = _fit(history, settings, lag_hours)

    light_scale = None
    if config.history.solar:
        place = config.location
        clear_sky = clear_sky_irradiance(grid.times, place.latitude, place.longitude)
        light_scale = light_per_irradiance(history.drivers.solar, clear_sky)
    return TrainedModel(
        model=final.model,
        light_scale=light_scale,
        inputs=model_inputs(config),
        trained_at=datetime.fromtimestamp(now, UTC).isoformat(timespec="seconds"),
        history_days=span * settings.step_seconds / 86400,
        windows=final.windows,
        rate_error=final.rate_error,
        holdout=_replay(older.model, history, first=holdout_start),
    )


def model_inputs(config: Config) -> dict[str, Any]:
    """Return the settings a model is only valid for; changing any of them needs a retrain."""
    return {
        "units": asdict(config.units),
        "history": asdict(config.history),
        "location": asdict(config.location),
        "training": asdict(config.training),
    }


def _fit(
    history: History, settings: TrainingSettings, lag_hours: float, until: int | None = None
) -> Fit:
    """Fit the model to the history, or to its first ``until`` grid points."""
    return fit(
        history.indoor,
        history.drivers,
        step_seconds=settings.step_seconds,
        lag_hours=lag_hours,
        window_steps=settings.window_steps,
        until=until,
    )


def _replay(
    model: ThermalModel, history: History, *, first: int, stop: int | None = None
) -> list[HorizonError]:
    """Measure how ``model`` predicts the history between grid points ``first`` and ``stop``."""
    return backtest(
        model,
        history.indoor,
        history.drivers,
        horizons_hours=_HORIZONS_HOURS,
        first=first,
        stop=stop,
    )


def _best_lag(
    history: History, settings: TrainingSettings, tuning_start: int, holdout_start: int
) -> float:
    """Return the lag time whose fit to the oldest history predicts the next part best."""
    drift = {}
    for lag_hours in _LAG_CANDIDATES_HOURS:
        model = _fit(history, settings, lag_hours, until=tuning_start).model
        if errors := _replay(model, history, first=tuning_start, stop=holdout_start):
            drift[lag_hours] = _mean_error(errors)
    if not drift:
        raise DataError(
            f"the history has no gap-free stretch of {max(_HORIZONS_HOURS):g} h to tune the "
            "model on; check the history queries for missing data, or train on more days"
        )
    return min(drift, key=drift.__getitem__)


def _mean_error(errors: list[HorizonError]) -> float:
    return float(np.mean([each.model_error for each in errors]))
