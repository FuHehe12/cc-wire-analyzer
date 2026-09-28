"""Transport cancellation and missing protocol terminals remain distinguishable."""
import pytest

from ccwa.query.projections import status


@pytest.mark.parametrize("terminal,errors,reasons,expected", [
    ("cancelled", [], [], "cancelled"),
    ("normal", [], ["protocol_terminal_missing"], "interrupted"),
    ("read_timeout", [], [], "network_error"),
    ("normal", [{}], ["protocol_terminal_missing"], "upstream_error"),
    ("normal", [], ["unknown_extension"], "unknown"),
    (None, [], ["protocol_terminal_missing"], "pending"),
])
def test_status_uses_observed_end_evidence(terminal, errors, reasons, expected):
    parsed = {"response": {"errors": errors}, "coverage": {"state": "partial" if reasons else "complete", "reasons": reasons}}
    assert status({"transport_end": terminal, "status_code": 200}, parsed) == expected
