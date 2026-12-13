import dataclasses
import json

import pytest
from fakes import ALL_DRIVERS, NOW, FakeMetrics, write_config
from house import simulate_house

from hvac_predict.config import Config
from hvac_predict.errors import ConfigError
from hvac_predict.model_file import load_model, save_model
from hvac_predict.training import TrainedModel, train

SETTINGS = {"history": ALL_DRIVERS, "training": {"days": 30.0}}


@pytest.fixture(scope="module")
def trained(tmp_path_factory) -> TrainedModel:
    """A model that train produced, fitted once for all the tests of its file."""
    house = simulate_house(days=30.0, end=NOW)
    config = write_config(tmp_path_factory.mktemp("training"), **SETTINGS)
    series = {"indoor": house.indoor, **dataclasses.asdict(house.drivers)}
    return train(config, FakeMetrics(series), now=NOW)


@pytest.fixture
def config(tmp_path) -> Config:
    """The configuration the model was trained for, with its files in this test's directory."""
    return write_config(tmp_path, **SETTINGS)


def test_a_model_survives_being_saved_and_loaded(trained, config, tmp_path):
    save_model(trained, config.model_path)
    save_model(trained, config.model_path)

    assert load_model(config.model_path, config) == trained
    assert sorted(path.name for path in tmp_path.iterdir()) == ["hvac-predict.toml", "model.json"]
    # The reader stops at 100,000 characters, which has to be far more than any model.
    assert len(config.model_path.read_text()) < 10_000


def test_a_weight_of_any_size_can_be_read_back(trained, config):
    # train writes a weight this large for a driver in an odd unit, so decide has to take it.
    huge = trained.model.coefficients | {"rain": -9.98e6}
    scaled = dataclasses.replace(
        trained, model=dataclasses.replace(trained.model, coefficients=huge)
    )
    save_model(scaled, config.model_path)

    assert load_model(config.model_path, config) == scaled


def test_saving_where_there_is_no_directory_is_reported(trained, tmp_path):
    with pytest.raises(ConfigError, match=r"cannot write .*nowhere/model.json"):
        save_model(trained, tmp_path / "nowhere" / "model.json")


@pytest.mark.parametrize(
    ("section", "change"),
    [
        pytest.param("units", {"temperature": "°F"}, id="the-unit"),
        pytest.param("training", {"step_minutes": 10}, id="the-step"),
    ],
)
def test_a_model_is_refused_once_the_settings_it_depends_on_change(
    trained, config, section, change
):
    save_model(trained, config.model_path)
    changed = dataclasses.replace(
        config, **{section: dataclasses.replace(getattr(config, section), **change)}
    )

    with pytest.raises(ConfigError, match=r"changed since .* was trained"):
        load_model(config.model_path, changed)


def test_a_file_that_is_malformed_is_called_that_whatever_it_was_trained_for(trained, config):
    save_model(trained, config.model_path)
    stored = json.loads(config.model_path.read_text())
    stored["windows"] = "many"
    config.model_path.write_text(json.dumps(stored))
    changed = dataclasses.replace(config, units=dataclasses.replace(config.units, temperature="°F"))

    with pytest.raises(ConfigError, match="not a model this version understands"):
        load_model(config.model_path, changed)


def test_a_missing_model_says_to_train_first(config):
    with pytest.raises(ConfigError, match="run `hvac-predict train` first"):
        load_model(config.model_path, config)


@pytest.mark.parametrize("content", ["not json", "[]", "{}", '{"format": 99}', '{"format": 1}'])
def test_a_file_that_is_not_a_model_is_refused(config, content):
    config.model_path.write_text(content)

    with pytest.raises(ConfigError, match="model"):
        load_model(config.model_path, config)


@pytest.mark.parametrize(
    ("content", "said"),
    [
        pytest.param("[" * 100_000, "nested too deep to read", id="nested-too-deep"),
        pytest.param(" " * 100_001, "longer than anything this tool writes", id="far-too-long"),
    ],
)
def test_a_file_no_model_could_be_in_is_not_read(config, content, said):
    config.model_path.write_text(content)

    with pytest.raises(ConfigError, match=f"cannot read the model at .*{said}"):
        load_model(config.model_path, config)


@pytest.mark.parametrize(
    ("where", "value"),
    [
        pytest.param(("format",), 2, id="another-format"),
        pytest.param(("format",), True, id="a-format-that-is-a-yes"),
        pytest.param(("extra",), 1, id="something-else-in-the-file"),
        pytest.param(("model", "extra"), 1, id="something-else-in-the-model"),
        pytest.param(("model", "step_seconds"), "300", id="a-step-in-quotes"),
        pytest.param(("model", "step_seconds"), -300, id="a-step-backwards"),
        pytest.param(("model", "step_seconds"), 300.0, id="a-step-with-a-decimal-point"),
        pytest.param(("model", "lag_hours"), float("nan"), id="a-lag-time-that-is-no-number"),
        pytest.param(("model", "lag_hours"), True, id="a-lag-time-that-is-a-yes"),
        pytest.param(("model", "coefficients"), [1.0, 2.0], id="weights-without-names"),
        pytest.param(("model", "coefficients", "extra"), 0.0, id="a-weight-nobody-fits"),
        pytest.param(
            ("model", "coefficients", "envelope"), -0.1, id="a-house-that-flees-the-weather"
        ),
        pytest.param(("model", "coefficients", "cooling"), 2.0, id="cooling-that-warms"),
        pytest.param(("model", "coefficients", "heating"), -1.0, id="a-furnace-that-cools"),
        pytest.param(("model", "coefficients", "bias"), float("inf"), id="a-weight-without-end"),
        pytest.param(("model", "coefficients", "solar"), "0.1", id="a-weight-in-quotes"),
        pytest.param(("model", "coefficients", "heating"), True, id="a-weight-that-is-a-yes"),
        pytest.param(("light_scale",), "bright", id="a-light-scale-in-words"),
        pytest.param(("light_scale",), True, id="a-light-scale-that-is-a-yes"),
        pytest.param(("windows",), -1, id="fewer-windows-than-none"),
        pytest.param(("windows",), 2.5, id="half-a-window"),
        pytest.param(("windows",), True, id="windows-that-are-a-yes"),
        pytest.param(("rate_error",), None, id="no-rate-error"),
        pytest.param(("history_days",), "sixty", id="days-in-words"),
        pytest.param(("trained_at",), 5, id="a-date-that-is-a-number"),
        pytest.param(("holdout",), {"hours": 1.0}, id="a-check-that-is-no-list"),
        pytest.param(("holdout",), "", id="a-check-that-is-text"),
        pytest.param(("holdout",), [{"hours": 1.0}], id="half-a-check"),
        pytest.param(("holdout", 0, "extra"), 1, id="something-else-in-a-check"),
        pytest.param(("holdout", 0, "hours"), "one", id="a-check-so-many-hours-ahead-in-words"),
        pytest.param(("holdout", 0, "model_error"), None, id="a-check-without-its-error"),
        pytest.param(("holdout", 0, "model_error"), True, id="a-check-whose-error-is-a-yes"),
        pytest.param(("holdout", 0, "no_change_error"), True, id="a-check-against-a-yes"),
        pytest.param(("holdout", 0, "runs"), -1, id="a-check-of-fewer-runs-than-none"),
        pytest.param(("holdout", 0, "runs"), True, id="a-check-of-yes-runs"),
    ],
)
def test_a_file_that_has_not_the_form_of_a_model_is_refused(trained, config, where, value):
    # HVP-025
    save_model(trained, config.model_path)
    stored = json.loads(config.model_path.read_text())
    holder = stored
    for key in where[:-1]:
        holder = holder[key]
    holder[where[-1]] = value
    config.model_path.write_text(json.dumps(stored))

    with pytest.raises(ConfigError, match="not a model this version understands"):
        load_model(config.model_path, config)


def test_a_model_without_one_of_its_weights_is_refused(trained, config):
    # HVP-025
    save_model(trained, config.model_path)
    stored = json.loads(config.model_path.read_text())
    del stored["model"]["coefficients"]["mass"]
    config.model_path.write_text(json.dumps(stored))

    with pytest.raises(ConfigError, match="not a model this version understands"):
        load_model(config.model_path, config)


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"holdout": []}, id="a-model-nobody-checked"),
        pytest.param({"light_scale": None}, id="no-light-scale-for-a-configured-sensor"),
    ],
)
def test_a_model_with_a_shortcoming_is_refused(trained, config, changes):
    # HVP-025. train would not have written it; test_training.py has every shortcoming.
    save_model(dataclasses.replace(trained, **changes), config.model_path)

    with pytest.raises(ConfigError, match="not a model this version understands"):
        load_model(config.model_path, config)
