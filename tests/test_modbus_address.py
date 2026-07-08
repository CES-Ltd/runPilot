"""Tests for Modbus address validation edge cases."""

import pytest

from runpilot.drivers.modbus import _parse_address


def test_valid_holding_register():
    assert _parse_address("40001") == (3, 0)
    assert _parse_address("49999") == (3, 9998)


def test_valid_input_register():
    assert _parse_address("30001") == (4, 0)
    assert _parse_address("39999") == (4, 9998)


def test_valid_discrete_input():
    assert _parse_address("10001") == (2, 0)
    assert _parse_address("19999") == (2, 9998)


def test_valid_coil():
    assert _parse_address("1") == (1, 0)
    assert _parse_address("9999") == (1, 9998)


def test_invalid_address_zero():
    with pytest.raises(ValueError, match="Invalid Modbus address"):
        _parse_address("0")


def test_invalid_address_out_of_range():
    with pytest.raises(ValueError, match="Invalid Modbus address"):
        _parse_address("50000")


def test_invalid_address_gap_20000():
    with pytest.raises(ValueError, match="Invalid Modbus address"):
        _parse_address("20000")


def test_invalid_address_40000():
    with pytest.raises(ValueError, match="Invalid Modbus address"):
        _parse_address("40000")
