"""Unit tests for BridgeManager log-line status parsing (exact b2bua.cpp strings)."""

from jiocalls.bridge_manager import BridgeManager


def test_bridge_inspect_line_matches_real_b2bua_output():
    states: list[tuple[str, str]] = []
    reauth_calls: list[str] = []

    mgr = BridgeManager(
        on_status=lambda s, m: states.append((s, m)),
        on_reauth_required=lambda m: reauth_calls.append(m),
    )

    mgr._inspect_line("[b2bua] SUCCESS: Registered with Jio IMS!", False)
    assert states[-1][0] == "registered"

    mgr._inspect_line("14:00:00.123  b2bua.cpp  Account 0 reg status: 200 (OK)", False)
    assert states[-1][0] == "registered"

    mgr._inspect_line("14:00:05.000  b2bua.cpp  Account 0 reg status: 403 (Forbidden)", False)
    assert states[-1][0] == "reauth"
    assert len(reauth_calls) == 1

    # Already notified should not spam reauth popup.
    mgr._inspect_line("14:00:06.000  b2bua.cpp  Account 0 reg status: 403 (Forbidden)", True)
    assert len(reauth_calls) == 1

    mgr._inspect_line("Error: local port 5061 is already in use", False)
    assert states[-1][0] == "error"
