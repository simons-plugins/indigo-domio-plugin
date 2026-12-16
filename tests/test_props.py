"""Pure-function tests for props.get_bool_prop (no indigo import needed)."""
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "Domio.indigoPlugin" / "Contents" / "Server Plugin"))

from props import get_bool_prop  # noqa: E402


@pytest.mark.parametrize("value,expected", [
    (True, True), (False, False),
    ("true", True), ("false", False), ("TRUE", True), (" true ", True), ("False", False),
    ("1", True), ("0", False), ("yes", True), ("no", False), ("on", True), ("off", False),
    ("", False),
    (1, True), (0, False), (1.0, True), (0.0, False),
])
def test_recognised_values(value, expected):
    logger = Mock()
    assert get_bool_prop({"playSound": value}, "playSound", not expected, logger) is expected
    logger.warning.assert_not_called()


@pytest.mark.parametrize("default", [True, False])
def test_absent_or_none_uses_default(default):
    logger = Mock()
    assert get_bool_prop({}, "playSound", default, logger) is default
    assert get_bool_prop({"playSound": None}, "playSound", default, logger) is default
    logger.warning.assert_not_called()


@pytest.mark.parametrize("default", [True, False])
def test_garbage_uses_default_and_warns_once(default):
    logger = Mock()
    assert get_bool_prop({"playSound": "maybe"}, "playSound", default, logger) is default
    logger.warning.assert_called_once()
    msg = logger.warning.call_args[0][0]
    assert "playSound" in msg and "str" in msg


def test_garbage_warning_clips_long_values():
    logger = Mock()
    get_bool_prop({"k": "x" * 500}, "k", True, logger)
    assert len(logger.warning.call_args[0][0]) < 200


def test_unrecognised_type_warns():
    logger = Mock()
    assert get_bool_prop({"k": ["true"]}, "k", True, logger) is True
    logger.warning.assert_called_once()


def test_no_logger_is_fine():
    assert get_bool_prop({"k": "maybe"}, "k", False) is False
