"""Test the wemportal utilities."""
import pytest

from custom_components.wemportal.utils import STALE_AFTER, UPDATED_AT, is_fresh


@pytest.mark.parametrize(
    ("entry", "fresh"),
    [
        pytest.param({"value": 1}, True, id="no_stamp"),
        pytest.param({"value": 1, UPDATED_AT: 1000.0}, True, id="no_limit"),
        pytest.param({UPDATED_AT: 1000.0, STALE_AFTER: 900}, True, id="new"),
        pytest.param({UPDATED_AT: 101.0, STALE_AFTER: 900}, True, id="just_within"),
        pytest.param({UPDATED_AT: 100.0, STALE_AFTER: 900}, False, id="just_outside"),
        pytest.param({UPDATED_AT: float("-inf"), STALE_AFTER: 900}, False, id="never"),
    ],
)
def test_is_fresh(entry: dict, fresh: bool) -> None:
    """Test a value is fresh until it is older than its limit."""
    assert is_fresh(entry, now=1000.0) is fresh
