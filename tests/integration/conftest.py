"""When YouTube itself refuses to answer, a network test is skipped, not failed."""

import pytest

from getthatvid.core.errors import ErrorCode, classify

# YouTube often asks servers (like CI's) to sign in. That says nothing about the app.
BLOCKED = (ErrorCode.SIGN_IN_BOT_CHECK, ErrorCode.RATE_LIMITED)


def blocked(message: str) -> bool:
    return classify(message).code in BLOCKED


@pytest.hookimpl(wrapper=True)
def pytest_pyfunc_call(pyfuncitem):
    try:
        return (yield)
    except Exception as exc:
        if pyfuncitem.get_closest_marker("network") and blocked(str(exc)):
            pytest.skip(f"blocked by YouTube: {classify(str(exc)).title}")
        raise
